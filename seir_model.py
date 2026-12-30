"""Modèles compartimentaux de la famille SEIR, paramétrés par la littérature.

Fonctions PURES - pas de base de données, pas de réseau, **bibliothèque standard
seulement** (`math`, `random`, `statistics`, et `meta_analysis`, pur lui aussi, pour la
méta-analyse à effets aléatoires des paramètres). Les numériques sont donc testables en CI
sans scipy/numpy. Intégrateur RK4 déterministe + un ensemble de propagation
d'incertitude qui échantillonne les distributions de paramètres issues des articles.

Sélection AUTOMATIQUE du modèle : la structure la plus riche que les paramètres
disponibles permettent - un seul membre de droite généralisé couvre toutes les
combinaisons (SIR, SEIR, SEIRD, SEIRS, SEIRDS…) :

  * compartiment latent E  ⇐ une période d'incubation est connue   → SEIR sinon SIR
  * compartiment décès D   ⇐ une létalité (CFR) est connue          → …D
  * immunité décroissante  ⇐ une durée d'immunité est connue (R→S)  → …S

`model_name()` déduit le libellé des indicateurs actifs.

Sorties (orientées santé publique), en séries journalières + résumé :
  incidence   nouvelles infections / jour   (β·S·I/N)
  prevalence  infectieux à l'instant t       (I)
  cumulative  infections cumulées            (∫ incidence)
  deaths      décès cumulés                  (D)            [si CFR]
  r_eff       nombre de reproduction effectif (R0·S/N)
  + pic (jour + hauteur) d'incidence et de prévalence, taux d'attaque, R0.

Convention : l'intégration se fait en FRACTIONS de population (numériquement
stable quel que soit N), les sorties sont remises à l'échelle en effectifs.
"""
from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from statistics import NormalDist

from meta_analysis import heterogeneity_band, pool_effects

# Pure (the standard library only): an error in both languages, `str()` in the request's.
from api.messages import TwoLanguageError, say

# 8 compartiments d'état intégrés : S, E, I, R, D, C, V, Q (C = infections cumulées,
# accumulateur monotone distinct - hors conservation S+E+I+R+D+V+Q = N). V (vaccinés) et
# Q (isolés/quarantaine) sont DÉSACTIVÉS (restent 0) sans leur paramètre → modèles de base
# strictement inchangés (S+E+I+R+D = N, cf. relation de taille finale).
_N_STATE = 8
_Z = 1.959963984540054  # quantile normal à 97.5 % (demi-largeur d'un IC 95 %)

# Plancher PHYSIQUE d'une durée épidémiologique (6 h). Une « période » tirée sous ce
# seuil ne décrit plus une maladie : gamma = 1/période explose et la trajectoire part
# à l'infini. À ne PAS confondre avec un plancher de POSITIVITÉ (~1e-9), qui convient
# à un taux mais transforme une durée en maladie impossible (cf. ParamDist.sample).
_MIN_PERIOD_DAYS = 0.25
# Champs exprimés en JOURS (durées) : plancher = _MIN_PERIOD_DAYS.
_PERIOD_FIELDS = frozenset((
    "infectious_period_days", "incubation_period_days", "immunity_duration_days",
))
# Champs exprimés en PROPORTION 0..1 : bornés des deux côtés à l'échantillonnage.
_FRACTION_FIELDS = frozenset(("cfr", "vaccine_efficacy"))

# ── Littérature grise (rapports de situation) vs littérature revue par les pairs ──
# Les poids de pooling (`weight_by_id`) valaient le score bibliométrique de l'article
# (devis, effectif, citations, récence, accès ouvert), ce qui faisait de ce score composite
# le juge de la qualité d'une étude : un rapport de situation y pesait 0.55 contre 0.774
# pour un essai randomisé (rapport 1.4), et dépassait même un case report revu par les
# pairs (0.386). Un seul chiffre de communiqué déplaçait alors un R0 poolé de 2.09 à 3.04.
# Ce score a quitté les poids (audit extraction_rob-2, analysis_synthesis-6) : la qualité
# d'une étude se juge par domaines, à la main, avec un outil (api/risk_of_bias.py), et ce
# jugement sert d'ANALYSE DE SENSIBILITÉ, jamais de poids. Les études pèsent donc à égalité,
# et les deux constantes ci-dessous bornent ce que la littérature grise peut peser ; cf.
# normalize_extracted_parameters.
GREY_WEIGHT_CAP = 0.10      # poids maximal d'une observation grise dans le pool
MIN_PEER_STUDIES = 2        # observations revues par les pairs requises avant tout pooling gris
#: Période infectieuse de repli, en jours, quand la littérature n'en donne aucune. Elle
#: était le DÉFAUT d'un champ de dataclass, donc appliquée sans que rien ne le dise,
#: alors qu'elle fixe gamma et donc la forme entière de la trajectoire.
DEFAULT_INFECTIOUS_PERIOD_DAYS = 7.0


@dataclass
class SeirParams:
    """Paramètres d'UNE trajectoire. Les champs à None/0 désactivent leur structure."""
    r0: float | None = None                       # nombre de reproduction de base
    beta: float | None = None                     # taux de transmission /j (sinon dérivé de r0)
    # None = non fourni. La valeur par défaut était 7.0, posée en silence : un corpus
    # qui rapporte un R0 sans période infectieuse - le cas de tous les scénarios de
    # production qui portent une projection - voyait gamma fixé à 1/7, donc
    # beta = R0/7, et le jour du pic, sa hauteur, le taux de croissance et la durée de
    # l'épidémie étaient tous décidés par une constante qu'aucun article n'a fournie,
    # sous une étiquette « issue de la littérature ».
    infectious_period_days: float | None = None   # → gamma = 1/période
    incubation_period_days: float | None = None   # → sigma ; présent ⇒ compartiment E (SEIR)
    cfr: float = 0.0                              # létalité 0..1 ; > 0 ⇒ compartiment D
    immunity_duration_days: float | None = None   # → omega ; présent ⇒ R→S (immunité décroissante)
    vaccination_rate: float | None = None         # → nu (fraction de S vaccinée /j) ; présent ⇒ V
    vaccine_efficacy: float = 1.0                 # ε (0..1) : fraction protégée par la vaccination
    quarantine_rate: float | None = None          # → kappa (fraction de I isolée /j) ; présent ⇒ Q
    population: float = 1_000_000.0
    initial_infected: float = 10.0
    initial_exposed: float = 0.0


def _rates(p: SeirParams) -> dict:
    """Convertit des paramètres « lisibles » (périodes, R0, CFR) en taux d'ODE + indicateurs.

    Lève ValueError si la période infectieuse n'est pas physiquement plausible : une
    durée nulle/négative donnait gamma = 1e6/j, soit une « maladie » qui infecte puis
    guérit en une fraction de seconde - et la trajectoire absurde qui va avec. Mieux
    vaut échouer franchement (simulate_ensemble écarte le tirage) que rendre un chiffre
    faux avec assurance."""
    per = p.infectious_period_days
    infectious_period_source = "literature"
    if per is None:
        # Repli ASSUMÉ, pas silencieux : la valeur et son statut repartent dans le
        # résumé, pour que le panneau et l'export puissent l'écrire.
        per = DEFAULT_INFECTIOUS_PERIOD_DAYS
        infectious_period_source = "assumed"
    if not math.isfinite(float(per)) or float(per) < _MIN_PERIOD_DAYS:
        raise TwoLanguageError(
            f"SEIR: implausible infectious period ({per!r} d; at least "
            f"{_MIN_PERIOD_DAYS} d). A missing parameter, or one in the wrong unit?",
            f"SEIR: période infectieuse implausible ({per!r} j ; minimum "
            f"{_MIN_PERIOD_DAYS} j). Paramètre manquant ou dans la mauvaise unité ?")
    gamma = 1.0 / float(per)
    # `r0_source` distingue une valeur ISSUE DE LA LITTÉRATURE d'un repli codé en dur.
    # Sans lui, l'UI présentait un R0 = 2.5 inventé comme s'il était sourcé (avec un IC
    # de largeur nulle, ce qui se lit comme une certitude).
    # Un R0/beta ABSENT est une donnée manquante : le repli prudent se justifie (et
    # s'annonce). Un R0/beta NÉGATIF OU NUL est une donnée FAUSSE : le remplacer
    # discrètement par 2.5 reviendrait à récompenser une extraction erronée par une
    # courbe épidémique d'allure crédible. On refuse.
    for _n, _v in (("r0", p.r0), ("beta", p.beta)):
        if _v is not None and float(_v) <= 0.0:
            raise TwoLanguageError(
                f"SEIR: {_n} = {_v!r} is invalid (it must be > 0). A parameter extracted wrongly?",
                f"SEIR: {_n} = {_v!r} est invalide (doit être > 0). Paramètre mal extrait ?")
    r0_source = "literature"
    if p.beta is not None and p.beta > 0:
        beta = p.beta
    elif p.r0 is not None and p.r0 > 0:
        beta = p.r0 * gamma
    else:
        beta = 2.5 * gamma  # repli prudent (R0 = 2.5) si ni beta ni r0 fournis
        r0_source = "assumed"
    has_e = bool(p.incubation_period_days and p.incubation_period_days > 0)
    sigma = 1.0 / p.incubation_period_days if has_e else 0.0
    has_waning = bool(p.immunity_duration_days and p.immunity_duration_days > 0)
    omega = 1.0 / p.immunity_duration_days if has_waning else 0.0
    cfr = min(max(p.cfr or 0.0, 0.0), 1.0)
    eff = min(max(p.vaccine_efficacy if p.vaccine_efficacy is not None else 1.0, 0.0), 1.0)
    nu = (p.vaccination_rate * eff) if (p.vaccination_rate and p.vaccination_rate > 0) else 0.0
    kappa = p.quarantine_rate if (p.quarantine_rate and p.quarantine_rate > 0) else 0.0
    # R0 = reproduction de BASE (sans intervention) = beta/gamma. Rc = reproduction
    # CONTRÔLÉE : l'isolement retire les infectieux au taux kappa, donc la durée
    # infectieuse effective tombe à 1/(gamma+kappa). Sans quarantaine, Rc == R0.
    # C'est Rc - pas R0 - qui doit piloter r_eff, sinon on affiche « R > 1 » sur une
    # épidémie que le modèle lui-même montre en train de s'éteindre.
    return {
        "beta": beta, "gamma": gamma, "sigma": sigma, "omega": omega, "cfr": cfr,
        "nu": nu, "kappa": kappa,
        "has_e": has_e, "has_death": cfr > 0.0, "has_waning": has_waning,
        "has_v": nu > 0.0, "has_q": kappa > 0.0,
        "r0": beta / gamma if gamma > 0 else float("nan"),
        "rc": beta / (gamma + kappa) if (gamma + kappa) > 0 else float("nan"),
        "r0_source": r0_source,
        "infectious_period_days": float(per),
        "infectious_period_source": infectious_period_source,
    }


def model_name(rates: dict) -> str:
    """Libellé du modèle effectivement simulé, assemblé compartiment par compartiment.

    Ordre canonique S [V] [E] I [Q] R [D] [S]. Rétro-compatible : sans vaccination ni
    quarantaine on retrouve exactement SIR/SEIR/SEIRD/SEIRS/SIRD… ; avec elles on obtient
    p. ex. SVEIR (vaccination) ou SEIQR (quarantaine)."""
    name = "S"
    if rates.get("has_v"):
        name += "V"
    if rates["has_e"]:
        name += "E"
    name += "I"
    if rates.get("has_q"):
        name += "Q"
    name += "R"
    if rates["has_death"]:
        name += "D"
    if rates["has_waning"]:
        name += "S"
    return name


def _deriv(y: list[float], r: dict) -> tuple[float, ...]:
    """Membre de droite généralisé (en fractions ; N = 1). Ordre : S, E, I, R, D, C, V, Q.

    Conservation : dS+dE+dI+dR+dD+dV+dQ = 0 (C est un accumulateur à part). Le flux de
    sortie infectieux (gamma·(I+Q)) se répartit CFR→décès, (1−CFR)→guérison ; sans période
    d'incubation, les nouvelles infections vont directement de S à I (pas de E). nu vaccine
    S→V (protection définitive dans ce modèle simple) ; kappa isole I→Q (Q reste infectieux
    au plan clinique mais ne transmet plus). Avec nu=kappa=0, se réduit exactement au SEIR."""
    s, e, i, rec, _d, _c, v, q = y
    inf = r["beta"] * s * i          # force d'infection · S = nouvelles infections/j
    waning = r["omega"] * rec        # R → S (0 sans immunité décroissante)
    vacc = r["nu"] * s               # S → V (0 sans vaccination)
    to_quar = r["kappa"] * i         # I → Q (0 sans quarantaine)
    exit_i = r["gamma"] * i          # sortie « naturelle » de I (guérison/décès)
    exit_q = r["gamma"] * q          # sortie de Q (même période infectieuse)
    to_death = r["cfr"] * (exit_i + exit_q)
    to_recov = (exit_i + exit_q) - to_death
    if r["has_e"]:
        ds = -inf - vacc + waning
        de = inf - r["sigma"] * e
        di = r["sigma"] * e - exit_i - to_quar
    else:
        ds = -inf - vacc + waning
        de = 0.0
        di = inf - exit_i - to_quar
    drec = to_recov - waning
    dd = to_death
    dc = inf
    dv = vacc
    dq = to_quar - exit_q
    return (ds, de, di, drec, dd, dc, dv, dq)


def _rk4_step(y: list[float], r: dict, dt: float) -> list[float]:
    """Un pas de Runge-Kutta d'ordre 4 (précis et stable pour des ODE SEIR non raides)."""
    k1 = _deriv(y, r)
    k2 = _deriv([y[j] + 0.5 * dt * k1[j] for j in range(_N_STATE)], r)
    k3 = _deriv([y[j] + 0.5 * dt * k2[j] for j in range(_N_STATE)], r)
    k4 = _deriv([y[j] + dt * k3[j] for j in range(_N_STATE)], r)
    return [y[j] + (dt / 6.0) * (k1[j] + 2 * k2[j] + 2 * k3[j] + k4[j])
            for j in range(_N_STATE)]


def simulate(p: SeirParams, days: int = 365, dt: float = 0.25) -> dict:
    """Intègre UNE trajectoire déterministe et renvoie séries journalières + résumé.

    Séries (effectifs) : `days`, `incidence`, `prevalence`, `cumulative`, `deaths`,
    `r_eff`. Résumé : `model`, `r0`, pics d'incidence/prévalence (jour + hauteur),
    `attack_rate` (0..1) et `total_deaths`."""
    r = _rates(p)
    n = max(float(p.population or 0.0), 1.0)
    i0 = min(max(float(p.initial_infected or 0.0), 0.0) / n, 1.0)
    e0 = min(max(float(p.initial_exposed or 0.0), 0.0) / n, 1.0 - i0)
    s0 = max(1.0 - i0 - e0, 0.0)
    # État : S, E, I, R, D, C, V, Q. C initial = déjà infectés (E+I) ; V/Q partent de 0.
    y = [s0, e0, i0, 0.0, 0.0, i0 + e0, 0.0, 0.0]

    steps_per_day = max(int(round(1.0 / max(dt, 1e-6))), 1)
    step = 1.0 / steps_per_day
    r0v = r["r0"]
    rcv = r["rc"]   # reproduction contrôlée (== r0 sans quarantaine) → pilote r_eff

    days_out: list[int] = []
    incidence: list[float] = []
    prevalence: list[float] = []
    cumulative: list[float] = []
    deaths: list[float] = []
    r_eff: list[float] = []
    susceptible: list[float] = []
    exposed: list[float] = []
    recovered: list[float] = []
    vaccinated: list[float] = []
    quarantined: list[float] = []

    def _record(t: int, yv: list[float]) -> None:
        s, _e, i, _rec, d, c, v, q = yv
        days_out.append(t)
        incidence.append(r["beta"] * s * i * n)  # nouvelles infections/j (effectifs)
        prevalence.append(i * n)
        cumulative.append(c * n)
        deaths.append(d * n)
        r_eff.append(rcv * s)
        susceptible.append(s * n)   # compartiments S / E / R / V / Q exposés aussi (effectifs)
        exposed.append(_e * n)
        recovered.append(_rec * n)
        vaccinated.append(v * n)
        quarantined.append(q * n)

    _record(0, y)
    for day in range(1, int(days) + 1):
        for _ in range(steps_per_day):
            y = _rk4_step(y, r, step)
            # Divergence numérique : NaN/inf. Le bornage ci-dessous ne peut PAS l'attraper
            # (`nan < 0.0` vaut False), donc sans ce test le NaN se propageait jusqu'au
            # résumé - attack_rate = nan, peak_prevalence = inf - sans la moindre erreur.
            if not all(math.isfinite(v) for v in y):
                raise TwoLanguageError(
                    f"SEIR: the integration diverged on day {day} "
                    f"(beta·dt too large? parameters out of range?)",
                    f"SEIR: l'intégration a divergé au jour {day} "
                    f"(beta·dt trop grand ? paramètres hors domaine ?)")
            # borne les micro-négatifs dus à l'arithmétique flottante (tous compartiments)
            if any(v < 0.0 for v in y):
                y = [v if v > 0.0 else 0.0 for v in y]
        _record(day, y)

    peak_inc_i = max(range(len(incidence)), key=lambda k: incidence[k])
    peak_prev_i = max(range(len(prevalence)), key=lambda k: prevalence[k])
    summary = {
        "model": model_name(r),
        "r0": round(r0v, 3),
        "r_control": round(rcv, 3),      # == r0 sans quarantaine
        "r0_source": r["r0_source"],     # "literature" | "assumed" (repli codé en dur)
        # La période infectieuse décide gamma, donc le pic et la durée. Sa provenance
        # compte autant que celle du R0, et elle n'était dite nulle part.
        "infectious_period_days": round(r["infectious_period_days"], 3),
        "infectious_period_source": r["infectious_period_source"],
        "peak_incidence": round(incidence[peak_inc_i], 2),
        "peak_incidence_day": days_out[peak_inc_i],
        "peak_prevalence": round(prevalence[peak_prev_i], 2),
        "peak_prevalence_day": days_out[peak_prev_i],
        "attack_rate": round(min(cumulative[-1] / n, 1.0), 4),
        "total_deaths": round(deaths[-1], 2),
        "total_vaccinated": round(vaccinated[-1], 2),      # 0 sans vaccination
        "peak_quarantine": round(max(quarantined), 2),     # 0 sans quarantaine
    }
    return {
        "model": summary["model"],
        "days": days_out,
        "incidence": incidence,
        "prevalence": prevalence,
        "cumulative": cumulative,
        "deaths": deaths,
        "r_eff": r_eff,
        "susceptible": susceptible,
        "exposed": exposed,
        "recovered": recovered,
        "vaccinated": vaccinated,
        "quarantined": quarantined,
        "summary": summary,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Ensemble : propagation de l'incertitude des paramètres issus de la littérature
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class ParamDist:
    """Distribution d'un paramètre : moyenne + IC 95 % (facultatif) issus du corpus.

    Échantillonnée comme une normale tronquée au domaine PHYSIQUE du paramètre. Sans IC
    (ou IC dégénéré), la valeur est fixe (== moyenne) - l'incertitude ne vient alors que
    des autres paramètres.

    `kind` porte l'UNITÉ, et donc le domaine valide :
      • "rate"     (défaut) : > 0, plancher de positivité ;
      • "period"   : une durée en JOURS, plancher `_MIN_PERIOD_DAYS` ;
      • "fraction" : une proportion, bornée à [0, 1].
    Sans cette distinction, un plancher de 1e-9 - correct pour un taux - s'appliquait à
    une durée et fabriquait, dans ~2 % des tirages de CHAQUE ensemble, une maladie dont
    la période infectieuse valait un milliardième de jour. Ces trajectoires absurdes
    (pics à 10⁷–10¹¹ cas/j) remontaient telles quelles dans l'IC publié.

    `scale` dit sur quelle échelle l'IC est symétrique : « linear » (défaut), ou l'échelle
    sur laquelle la méta-analyse à effets aléatoires l'a calculé, « log » pour R0 et les
    durées, « logit » pour une proportion (cf. `random_effects_pool`). Un tel IC est
    asymétrique en clair : le tirage se fait alors sur son échelle, normale de centre
    log(moyenne) ou logit(moyenne), puis se ramène en clair, et l'intervalle tiré est
    celui que le pool lui donne (sa prédiction quand il en a une, cf.
    `params_to_distributions`). Une échelle que les bornes ne permettent pas (borne nulle,
    proportion hors de ]0, 1[) retombe sur la normale en clair."""
    mean: float
    ci_low: float | None = None
    ci_high: float | None = None
    kind: str = "rate"
    scale: str = "linear"

    def sd(self) -> float:
        if (self.ci_low is not None and self.ci_high is not None
                and self.ci_high > self.ci_low):
            return (self.ci_high - self.ci_low) / (2.0 * _Z)
        return 0.0

    def _transformed(self) -> tuple[float, float, object] | None:
        """(centre, écart-type, retour en clair) sur l'échelle `scale`, ou None quand elle
        ne s'applique pas (échelle linéaire, bornes absentes ou hors de son domaine)."""
        lo, hi, m = self.ci_low, self.ci_high, float(self.mean)
        if lo is None or hi is None or not hi > lo:
            return None
        if self.scale == "log" and lo > 0 and m > 0:
            return math.log(m), (math.log(hi) - math.log(lo)) / (2.0 * _Z), math.exp
        if self.scale == "logit" and 0 < lo and hi < 1 and 0 < m < 1:
            def _lg(x: float) -> float:
                return math.log(x / (1.0 - x))
            # `_expit` (below, read at call time) never overflows, whatever the draw.
            return _lg(m), (_lg(hi) - _lg(lo)) / (2.0 * _Z), _expit
        return None

    def bounds(self) -> tuple[float, float]:
        """Domaine physique (min, max) du paramètre, selon son unité."""
        if self.kind == "period":
            return (_MIN_PERIOD_DAYS, float("inf"))
        if self.kind == "fraction":
            return (0.0, 1.0)
        return (1e-9, float("inf"))

    def sample(self, rng: random.Random) -> float:
        sd = self.sd()
        lo, hi = self.bounds()
        if sd <= 0.0:
            return min(max(float(self.mean), lo), hi)
        tr = self._transformed()
        if tr is not None:
            centre, tsd, back = tr
            # Le même rejet qu'en clair : une durée tirée sous le plancher physique est retirée.
            for _ in range(64):
                try:
                    v = back(rng.gauss(centre, tsd))
                except OverflowError:
                    continue
                if lo <= v <= hi:
                    return v
            return min(max(float(self.mean), lo), hi)
        # Normale TRONQUÉE par rejet : on retire tant que le tirage sort du domaine,
        # plutôt que de l'écraser sur la borne (ce qui empilait des valeurs impossibles
        # exactement AU plancher et biaisait la queue basse de l'IC).
        for _ in range(64):
            v = rng.gauss(self.mean, sd)
            if lo <= v <= hi:
                return v
        return min(max(float(self.mean), lo), hi)  # IC pathologique → repli sur la moyenne


# Paramètres dont la PRÉSENCE change la structure du modèle (E / D / R→S). Ils
# fixent la structure pour tout l'ensemble ; seules les VALEURS varient d'un tirage
# à l'autre (on ne veut pas que le modèle « clignote » entre tirages).
_STRUCTURAL = ("incubation_period_days", "cfr", "immunity_duration_days",
               "vaccination_rate", "quarantine_rate")
_PARAM_FIELDS = (
    "r0", "beta", "infectious_period_days", "incubation_period_days",
    "cfr", "immunity_duration_days", "population", "initial_infected",
    "initial_exposed", "vaccination_rate", "vaccine_efficacy", "quarantine_rate",
)


def _kind_for(field: str) -> str:
    """Unité d'un champ de `_PARAM_FIELDS` → domaine d'échantillonnage (cf. ParamDist)."""
    if field in _PERIOD_FIELDS:
        return "period"
    if field in _FRACTION_FIELDS:
        return "fraction"
    return "rate"


def _as_dist(v, field: str | None = None) -> ParamDist | None:
    """Coerce en ParamDist en RENSEIGNANT l'unité déduite du nom du champ, faute de quoi
    une durée serait échantillonnée avec le plancher d'un taux (cf. ParamDist)."""
    if v is None:
        return None
    kind = _kind_for(field) if field else "rate"
    if isinstance(v, ParamDist):
        # Une distribution construite sans `kind` explicite hérite de celui du champ.
        if field and v.kind == "rate" and kind != "rate":
            return ParamDist(v.mean, v.ci_low, v.ci_high, kind, v.scale)
        return v
    return ParamDist(mean=float(v), kind=kind)


def _percentile(sorted_vals: list[float], q: float) -> float:
    """Percentile (interpolation linéaire) d'une liste DÉJÀ triée. q en 0..100."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (q / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _band(series_per_sample: list[list[float]], lo_q: float, hi_q: float) -> dict:
    """Agrège N trajectoires (une liste par tirage) en médiane + IC par pas de temps.

    Les valeurs non finies sont ÉCARTÉES avant le tri : `sorted()` sur une colonne
    contenant NaN ne lève rien et rend une liste NON triée, ce qui cassait silencieusement
    la garantie q05 ≤ q50 ≤ q95 (bande « basse » tracée au-dessus de la médiane)."""
    if not series_per_sample:
        return {"median": [], "lower": [], "upper": []}
    horizon = len(series_per_sample[0])
    median, lower, upper = [], [], []
    for t in range(horizon):
        col = sorted(v for v in (s[t] for s in series_per_sample) if math.isfinite(v))
        median.append(_percentile(col, 50.0))
        lower.append(_percentile(col, lo_q))
        upper.append(_percentile(col, hi_q))
    return {"median": median, "lower": lower, "upper": upper}


def _run_is_finite(res: dict) -> bool:
    """Un tirage est retenu seulement si TOUTES ses séries et son résumé sont finis."""
    for key in ("incidence", "prevalence", "cumulative", "deaths", "r_eff",
                "susceptible", "exposed", "recovered", "vaccinated", "quarantined"):
        if any(not math.isfinite(v) for v in res.get(key, ())):
            return False
    return all(math.isfinite(v) for v in res["summary"].values()
               if isinstance(v, (int, float)) and not isinstance(v, bool))


def simulate_ensemble(
    params: dict,
    days: int = 365,
    n_samples: int = 300,
    seed: int = 12345,
    ci: tuple[float, float] = (2.5, 97.5),
) -> dict:
    """Échantillonne les distributions de paramètres → N trajectoires → médiane + IC.

    `params` associe un nom (cf. `_PARAM_FIELDS`) à un float (fixe) ou à un `ParamDist`
    (moyenne + IC issus du corpus). La structure du modèle est déterminée UNE fois par
    la présence des clés structurelles (incubation/cfr/immunité). Renvoie, pour chaque
    sortie (incidence/prevalence/cumulative/deaths/r_eff), `{median, lower, upper}`,
    plus `days`, `model`, `n_samples` et un `summary` agrégé (pics, taux d'attaque, R0
    en médiane [IC]). Déterministe pour un `seed` donné."""
    rng = random.Random(seed)
    dists = {k: _as_dist(params.get(k), k) for k in _PARAM_FIELDS}
    n_samples = max(int(n_samples), 1)
    lo_q, hi_q = ci

    runs: list[dict] = []
    dropped = 0
    for _ in range(n_samples):
        kwargs = {}
        for k in _PARAM_FIELDS:
            d = dists[k]
            if d is None:
                continue  # laisse le défaut du dataclass (et, pour les structurels, désactive)
            kwargs[k] = d.sample(rng)
        try:
            res = simulate(SeirParams(**kwargs), days=days)
        except Exception:
            dropped += 1
            continue  # un tirage numériquement pathologique ne casse pas l'ensemble
        # Un tirage divergent doit être écarté de TOUTES les séries et du résumé, pas
        # neutralisé série par série : sinon les bandes reposent sur des sous-ensembles
        # de tirages différents et cessent d'être cohérentes entre elles.
        if not _run_is_finite(res):
            dropped += 1
            continue
        runs.append(res)

    if not runs:
        raise TwoLanguageError("SEIR ensemble: no valid trajectory (invalid parameters?)",
                               "SEIR ensemble: aucune trajectoire valide (paramètres invalides ?)")

    out: dict = {
        "model": runs[0]["model"],
        "n_samples": len(runs),
        "n_dropped": dropped,   # tirages écartés : diagnostic d'un IC d'entrée trop large
        "days": runs[0]["days"],
    }
    for key in ("incidence", "prevalence", "cumulative", "deaths", "r_eff",
                "susceptible", "exposed", "recovered", "vaccinated", "quarantined"):
        out[key] = _band([r[key] for r in runs], lo_q, hi_q)

    def _sum_band(field: str) -> dict:
        col = sorted(r["summary"][field] for r in runs)
        return {
            "median": round(_percentile(col, 50.0), 4),
            "lower": round(_percentile(col, lo_q), 4),
            "upper": round(_percentile(col, hi_q), 4),
        }

    out["summary"] = {
        "model": runs[0]["model"],
        # La structure du modèle est fixée pour tout l'ensemble : la provenance du R0
        # (littérature vs repli codé en dur) l'est donc aussi.
        "r0_source": runs[0]["summary"]["r0_source"],
        "infectious_period_days": runs[0]["summary"]["infectious_period_days"],
        "infectious_period_source": runs[0]["summary"]["infectious_period_source"],
        "r0": _sum_band("r0"),
        "r_control": _sum_band("r_control"),
        "peak_incidence": _sum_band("peak_incidence"),
        "peak_incidence_day": _sum_band("peak_incidence_day"),
        "peak_prevalence": _sum_band("peak_prevalence"),
        "peak_prevalence_day": _sum_band("peak_prevalence_day"),
        "attack_rate": _sum_band("attack_rate"),
        "total_deaths": _sum_band("total_deaths"),
        "total_vaccinated": _sum_band("total_vaccinated"),
        "peak_quarantine": _sum_band("peak_quarantine"),
    }
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Calibration : ajuste R0 (+ un facteur d'échelle) sur une série OBSERVÉE
# ─────────────────────────────────────────────────────────────────────────────
_SEIRPARAMS_FIELDS = frozenset((
    "r0", "beta", "infectious_period_days", "incubation_period_days", "cfr",
    "immunity_duration_days", "vaccination_rate", "vaccine_efficacy",
    "quarantine_rate", "population", "initial_infected", "initial_exposed",
))


def _interp_at(axis: list[int], series: list[float], x: float) -> float:
    """Interpolation linéaire de `series` (indexée par `axis` croissant) au point x."""
    if not axis:
        return 0.0
    if x <= axis[0]:
        return float(series[0])
    if x >= axis[-1]:
        return float(series[-1])
    lo, hi = 0, len(axis) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if axis[mid] <= x:
            lo = mid
        else:
            hi = mid
    x0, x1 = axis[lo], axis[hi]
    if x1 == x0:
        return float(series[lo])
    f = (x - x0) / (x1 - x0)
    return float(series[lo]) * (1.0 - f) + float(series[hi]) * f


def _fit_shift_scale(axis, series, xs, ys, max_shift: float, steps: int = 60):
    """Meilleur décalage temporel τ ≥ 0 (le modèle a démarré τ jours AVANT la 1re
    observation) alignant model[x+τ] sur l'observé, avec l'échelle d'amplitude k
    optimale (moindres carrés) pour chaque τ. Renvoie (τ, k, sse). Une série observée
    réelle est une FENÊTRE d'une épidémie en cours : sans ce décalage, la forme ne
    s'aligne pas sur la courbe du modèle (qui part de t=0)."""
    def _at(tau):
        m = [_interp_at(axis, series, x + tau) for x in xs]
        denom = sum(v * v for v in m)
        k = (sum(mi * yi for mi, yi in zip(m, ys)) / denom) if denom > 1e-12 else 0.0
        if k < 0:
            k = 0.0
        return k, sum((k * mi - yi) ** 2 for mi, yi in zip(m, ys))
    max_shift = max(0.0, float(max_shift))
    step = (max_shift / steps) if max_shift > 0 else 1.0
    best, tau = None, 0.0
    while tau <= max_shift + 1e-9:
        k, sse = _at(tau)
        if best is None or sse < best[2]:
            best = (tau, k, sse)
        tau += step
    if max_shift > 0:                                # raffinement local
        s = step
        for _ in range(20):
            improved = False
            for tau in (best[0] - s, best[0] + s):
                if 0.0 <= tau <= max_shift:
                    k, sse = _at(tau)
                    if sse < best[2]:
                        best, improved = (tau, k, sse), True
            if not improved:
                s *= 0.5
    return best


def calibrate_to_observed(observed, base_params: dict, column: str = "incidence",
                          days: int | None = None, r0_bounds: tuple = (0.4, 8.0),
                          grid: int = 48) -> dict:
    """Ajuste R0 à une série OBSERVÉE par moindres carrés. L'écart d'UNITÉ entre le
    modèle (effectifs) et l'observé (cas, %, /100k…) est absorbé par un facteur
    d'échelle multiplicatif k, optimal analytiquement pour chaque R0 (moindres carrés
    linéaires) - on ajuste ainsi la FORME/TIMING via R0 et l'AMPLITUDE via k.

    `observed` = liste de (jour_offset, valeur) ; `base_params` = valeurs (moyennes)
    des autres paramètres (période infectieuse, incubation, cfr, population…) ;
    `column` ∈ {incidence, prevalence, cumulative, deaths}. Renvoie `{ok, fitted_r0,
    scale, rmse, r2, n_points, column, horizon_days}`. PUR : n'appelle que `simulate`
    (pas de dépendance scientifique), donc testable sans réseau ni base."""
    pts = []
    for d, v in (observed or []):
        try:
            dd, vv = float(d), float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(dd) and math.isfinite(vv) and dd >= 0:
            pts.append((dd, vv))
    if len(pts) < 3:
        return {"ok": False, "reason": say("at least 3 observed points are required",
                                           "au moins 3 points observés requis"), "n_points": len(pts)}
    if column not in ("incidence", "prevalence", "cumulative", "deaths"):
        column = "incidence"
    xs = [d for d, _ in pts]
    ys = [v for _, v in pts]
    horizon = max(2, min(int(days or (max(xs) + 1)), 3650))
    ymean = sum(ys) / len(ys)
    sst = sum((y - ymean) ** 2 for y in ys) or 1e-9
    base = {k: v for k, v in (base_params or {}).items() if k in _SEIRPARAMS_FIELDS}

    max_shift = max(0.0, horizon - max(xs) - 1)

    def _sse(r0: float):
        p = dict(base)
        p["r0"] = r0
        p.pop("beta", None)                      # laisser R0 piloter beta
        try:
            res = simulate(SeirParams(**p), days=horizon)
        except Exception:
            return (float("inf"), 0.0, 0.0)
        tau, k, sse = _fit_shift_scale(res["days"], res[column], xs, ys, max_shift)
        return (sse, k, tau)

    lo, hi = r0_bounds
    best = None
    for j in range(grid + 1):                    # balayage grossier sur R0
        r0 = lo + (hi - lo) * j / grid
        sse, k, tau = _sse(r0)
        if best is None or sse < best[0]:
            best = (sse, r0, k, tau)
    step = (hi - lo) / grid                       # raffinement local (descente 1D)
    for _ in range(24):
        improved = False
        for r0 in (best[1] - step, best[1] + step):
            if lo <= r0 <= hi:
                sse, k, tau = _sse(r0)
                if sse < best[0]:
                    best, improved = (sse, r0, k, tau), True
        if not improved:
            step *= 0.5
    sse, r0, k, tau = best
    return {
        "ok": True, "fitted_r0": round(r0, 4), "scale": k, "shift_days": round(tau, 1),
        "rmse": (sse / len(ys)) ** 0.5, "r2": round(1.0 - sse / sst, 4),
        "n_points": len(ys), "column": column, "horizon_days": horizon,
    }


def align_observed(points) -> dict:
    """Normalise une série observée hétérogène `[{date|day, value}]` en offsets JOUR
    alignés sur l'axe du modèle. Les dates ISO deviennent des offsets depuis la PLUS
    ANCIENNE (jour 0) ; les jours numériques sont gardés tels quels. Renvoie
    `{points:[(day:float, value:float)], start_date:str|None, n:int}` trié par jour.
    PUR - ancre le t=0 du modèle sur la première observation."""
    import re as _re
    from datetime import date as _date
    parsed = []
    for p in (points or []):
        if isinstance(p, dict):
            raw = p.get("date", p.get("day"))
            val = p.get("value")
        else:
            raw = p[0] if p else None
            val = p[1] if p and len(p) > 1 else None
        fv = _num_or_none(val)
        if fv is None:
            continue
        s = str(raw).strip()
        if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            try:
                _y, _m, _d = (int(x) for x in s.split("-"))
                parsed.append((_date(_y, _m, _d), None, fv))
            except ValueError:
                continue
        else:
            dn = _num_or_none(raw)
            if dn is not None:
                parsed.append((None, float(dn), fv))
    if not parsed:
        return {"points": [], "start_date": None, "n": 0}
    iso_dates = [d for d, _, _ in parsed if d is not None]
    start = min(iso_dates) if iso_dates else None
    out = []
    for d_iso, d_num, fv in parsed:
        if d_iso is not None and start is not None:
            out.append((float((d_iso - start).days), fv))
        elif d_num is not None:
            out.append((float(d_num), fv))
    out.sort(key=lambda t: t[0])
    return {"points": out, "start_date": start.isoformat() if start else None, "n": len(out)}


def scale_observed_to_model(observed, base_params: dict, column: str = "incidence",
                            days: int | None = None) -> dict:
    """Échelle d'amplitude (moindres carrés) mappant le modèle COURANT (params fixes)
    sur la série observée, + le R² obtenu. Renvoie `{scale, r2, points:[{day, value}]}`
    où `value = observé/scale` ré-exprime l'observé en UNITÉS MODÈLE, prêt à superposer
    à la courbe. PUR. `scale=None` si non calculable (garde l'observé brut)."""
    valid = column if column in ("incidence", "prevalence", "cumulative", "deaths") else "incidence"
    pts = [(float(d), float(v)) for d, v in (observed or []) if _num_or_none(v) is not None]
    if not pts:
        return {"scale": None, "r2": None, "points": []}
    xs = [d for d, _ in pts]
    ys = [v for _, v in pts]
    horizon = max(2, min(int(days or (max(xs) + 1)), 3650))
    base = {k: v for k, v in (base_params or {}).items() if k in _SEIRPARAMS_FIELDS}
    raw_pts = [{"day": d, "value": v} for d, v in pts]
    try:
        res = simulate(SeirParams(**base), days=horizon)
    except Exception:
        return {"scale": None, "r2": None, "shift_days": 0.0, "points": raw_pts}
    max_shift = max(0.0, horizon - max(xs) - 1)
    tau, k, sse = _fit_shift_scale(res["days"], res[valid], xs, ys, max_shift)
    if k <= 0:
        return {"scale": None, "r2": None, "shift_days": 0.0, "points": raw_pts}
    ymean = sum(ys) / len(ys)
    sst = sum((y - ymean) ** 2 for y in ys) or 1e-9
    # points placés au JOUR MODÈLE aligné (x + τ), valeur ré-exprimée en unités modèle
    return {"scale": k, "r2": round(1.0 - sse / sst, 4), "shift_days": round(tau, 1),
            "points": [{"day": d + tau, "value": v / k} for d, v in pts]}


# ─────────────────────────────────────────────────────────────────────────────
# Paramètres extraits de la littérature → entrées du modèle
# ─────────────────────────────────────────────────────────────────────────────
# Paramètres épidémiologiques qu'on tente d'extraire du corpus (via LLM, cf. main).
# `serial_interval_days` sert au recoupement de R0 et à l'affichage ; il n'est PAS
# consommé par simulate_ensemble (clé inconnue de _PARAM_FIELDS → simplement ignorée).
_EXTRACTED_FIELDS = (
    "r0", "infectious_period_days", "incubation_period_days",
    "cfr", "immunity_duration_days", "serial_interval_days",
)


def _num_or_none(v):
    """float fini, ou None (couvre None, '', texte, NaN/inf)."""
    try:
        if v is None or v == "":
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


_PERCENT_UNITS = frozenset(("%", "percent", "percentage", "pourcent", "pourcentage",
                            "per cent", "pct", "%%"))


def _is_percent_unit(unit) -> bool:
    """Vrai si l'unité déclarée dit « pour-cent » (et non « proportion » / vide)."""
    u = str(unit or "").strip().lower()
    return u in _PERCENT_UNITS


#: Au-delà, une létalité n'a de lecture ni comme proportion ni comme pourcentage.
CFR_PERCENT_MAX = 100.0


def cfr_as_fraction(value, percent_unit: bool = False) -> tuple[float | None, str | None]:
    """Une létalité lue en PROPORTION, et comment : (valeur, « fraction » | « percent » |
    « dropped »), ou (None, None) sans valeur. Dans [0, 1], une proportion ; dans
    ]1, 100], un pourcentage (2.5 vaut 0.025) ; au-delà, ou négative, écartée. Une unité
    déclarée en pour-cent divise toute valeur de [0, 100]. PUR.

    Une valeur au-dessus de 1 était bornée à 1.0, c'est-à-dire 100 % de décès : une
    létalité de 2.5 % rapportée « 2.5 » sans unité devenait une mort certaine (audit
    A6-16)."""
    v = _num_or_none(value)
    if v is None:
        return None, None
    if v < 0.0 or v > CFR_PERCENT_MAX:
        return None, "dropped"
    if percent_unit:
        return v / 100.0, "percent"
    if v <= 1.0:
        return v, "fraction"
    return v / 100.0, "percent"


def _normalise_cfr_block(blk: dict, notes: dict) -> dict:
    """Le bloc `cfr` d'une extraction, chaque nombre ramené en proportion par
    `cfr_as_fraction` : la valeur narrative et son intervalle selon l'unité déclarée,
    chaque observation par étude selon sa valeur. Ce qui est lu en pour-cent et ce qui
    est écarté est compté dans `notes`. PUR."""
    out = dict(blk)
    pct = _is_percent_unit(blk.get("unit"))
    val, how = cfr_as_fraction(blk.get("value"), pct)
    if how in ("percent", "dropped"):
        notes["cfr_read_as_percent" if how == "percent" else "cfr_dropped"] += 1
    out["value"] = val
    # L'intervalle suit la lecture de la valeur : un pourcentage l'est des deux côtés.
    _pct_ci = pct or how == "percent"
    for k in ("ci_low", "ci_high"):
        b, _h = cfr_as_fraction(blk.get(k), _pct_ci)
        out[k] = b if val is not None else None
    if isinstance(blk.get("observations"), list):
        obs = []
        for o in blk["observations"]:
            if not isinstance(o, dict):
                continue
            ov, ohow = cfr_as_fraction(o.get("value"))
            if ohow == "dropped":
                notes["cfr_dropped"] += 1
                continue
            if ov is None:
                continue
            if ohow == "percent":
                notes["cfr_read_as_percent"] += 1
            o2 = {**o, "value": ov}
            for k in ("ci_low", "ci_high"):
                if k in o:
                    o2[k], _h = cfr_as_fraction(o.get(k), ohow == "percent")
            # Un écart-type ou une erreur type suit la valeur : en points de pourcentage
            # quand elle l'était (la méta-analyse en tire l'erreur type de l'étude).
            for k in ("sd", "se"):
                _d = _num_or_none(o.get(k))
                if _d is not None and ohow == "percent":
                    o2[k] = _d / 100.0
            obs.append(o2)
        out["observations"] = obs
    # Tout est désormais une proportion : l'unité le dit, et la conversion d'unité plus
    # bas ne s'applique plus une seconde fois.
    out["unit"] = "proportion"
    return out


def _coerce_ids(prov) -> list[int]:
    """Ids d'articles coercés en int et dédupliqués, dans l'ordre - sans filtrage."""
    out: list[int] = []
    for i in prov or []:
        try:
            iv = int(i)
        except (TypeError, ValueError):
            continue
        if iv not in out:
            out.append(iv)
    return out


def _clean_provenance(prov, valid_ids: set) -> list[int]:
    """Ne garde que des ids d'articles RÉELS (présents dans `valid_ids`), dédupliqués,
    dans l'ordre. Coerce en int ; ignore ce qui n'est pas un id valide."""
    out: list[int] = []
    for i in prov or []:
        try:
            iv = int(i)
        except (TypeError, ValueError):
            continue
        if iv in valid_ids and iv not in out:
            out.append(iv)
    return out


def normalize_extracted_parameters(raw, valid_ids=None, weight_by_id=None,
                                   grey_ids=None, grey_weight_cap=GREY_WEIGHT_CAP,
                                   min_peer_studies=MIN_PEER_STUDIES, rob_by_id=None) -> dict:
    """Nettoie le bloc `epidemic_parameters` d'une extraction LLM en un bloc
    DÉTERMINISTE : nombres coercés, provenance filtrée sur `valid_ids` (le pool
    pertinent - si fourni), et SEULS les paramètres dont la valeur centrale est un
    nombre conservés. Renvoie
    ``{applicable, disease, params:{nom:{value,ci_low,ci_high,unit,n_studies,provenance}},
    params_context, cited}``.
    Si `weight_by_id` est fourni ET qu'un paramètre porte des `observations` par étude,
    l'estimation « narrative » du LLM est REMPLACÉE par un POOL NUMÉRIQUE - plus rigoureux
    et reproductible : une méta-analyse à effets aléatoires (`random_effects_pool`, sur
    l'échelle log ou logit) dès que `RE_MIN_STUDIES` études revues par les pairs disent
    leur incertitude, le RISQUE DE BIAIS jugé à la main (`rob_by_id`) y servant d'analyse de
    sensibilité ; la moyenne pondérée (`pool_weighted`, études à égalité) sinon. Chaque paramètre dit lequel (`method`) et en
    porte le détail (`pooling`). Pur (aucune I/O) : testable sans base ni réseau.

    `grey_ids` - les observations issues de LITTÉRATURE GRISE (rapports de situation
    ReliefWeb, communiqués). Elles sont soumises à deux règles, car `weight_by_id` EST
    le poids de pooling et un rapport de situation y valait 0.55 contre 0.774 pour un
    essai randomisé - un rapport dépassait même un case report revu par les pairs (0.386) :

      1. la littérature grise ne peut jamais ÉTABLIR un paramètre. Sous
         `min_peer_studies` observations revues par les pairs, les observations grises
         sont retirées du pool et renvoyées à part dans `params_context` (« rapporté sur
         le terrain, non poolé ») - jamais transmises à `params_to_distributions` ;
      2. quand des données revues par les pairs existent, la grise entre avec un poids
         plafonné à `grey_weight_cap` (0.10), soit ≥ 6× plus léger qu'un article médiocre.
         Elle peut nuancer ; elle ne peut pas piloter.

    Mesuré : deux articles à R0 = 2.0 et 2.2 plus un rapport annonçant 6.0 faisaient
    passer le R0 poolé de 2.09 à 3.04 (+46 %) avec une borne basse d'IC à −0.25. Avec le
    plafond : 2.31. Les valeurs par défaut reproduisent EXACTEMENT le comportement
    antérieur quand `grey_ids` est vide."""
    valid = set(valid_ids) if valid_ids is not None else None
    grey = {int(g) for g in (grey_ids or []) if _num_or_none(g) is not None}
    params: dict = {}
    params_context: dict = {}
    cited: list[int] = []
    # Ce que la lecture des létalités a converti ou écarté : le spec le garde dans `_meta`.
    notes = {"cfr_read_as_percent": 0, "cfr_dropped": 0}
    if not isinstance(raw, dict):
        return {"applicable": False, "disease": None, "params": {},
                "params_context": {}, "cited": [], "normalisation": notes}
    for name in _EXTRACTED_FIELDS:
        blk = raw.get(name)
        if not isinstance(blk, dict):
            continue
        if name == "cfr":
            blk = _normalise_cfr_block(blk, notes)
        val = _num_or_none(blk.get("value"))         # estimation LLM (peut être None)
        value_source = "narrative" if val is not None else None
        lo = _num_or_none(blk.get("ci_low"))
        hi = _num_or_none(blk.get("ci_high"))
        if lo is not None and hi is not None and lo > hi:
            lo, hi = None, None  # IC incohérent → ignoré (pas de fausse incertitude)
        # Sans `valid_ids`, on ne peut pas FILTRER la provenance - mais la jeter revenait
        # à annoncer « n études » sans le moindre article cliquable en face. On la garde
        # telle quelle (dédupliquée, coercée en int) ; le filtrage n'a lieu que si un pool
        # de référence est fourni.
        prov = (_clean_provenance(blk.get("provenance"), valid) if valid is not None
                else _coerce_ids(blk.get("provenance")))
        try:
            n_studies = int(blk.get("n_studies"))
        except (TypeError, ValueError):
            n_studies = 0

        # Pooling NUMÉRIQUE (prioritaire sur l'estimation LLM) dès qu'une étude réelle
        # fournit une observation : une méta-analyse à effets aléatoires quand au moins
        # RE_MIN_STUDIES études disent leur incertitude, la moyenne pondérée par la qualité
        # sinon. `method` et `pooling` disent lequel, et pourquoi.
        method = "narrative" if val is not None else None
        pooling: dict | None = None
        also_cited: list[int] = []
        if weight_by_id is not None and isinstance(blk.get("observations"), list):
            _obs, _grey_obs = [], []
            for o in blk["observations"]:
                if not isinstance(o, dict):
                    continue
                try:
                    _aid = int(o.get("article_id"))
                except (TypeError, ValueError):
                    continue
                if valid is not None and _aid not in valid:
                    continue
                (_grey_obs if _aid in grey else _obs).append(o)
            # Les études revues par les pairs qui disent leur incertitude : assez d'entre
            # elles, et le paramètre est une méta-analyse. La littérature grise n'y entre
            # pas : l'intervalle d'un rapport de situation est rarement celui d'un
            # échantillon, et un poids d'inverse de variance la laisserait piloter.
            _effects, _without = study_effects(_obs, name)
            if len(_effects) >= RE_MIN_STUDIES:
                re_pool = random_effects_pool(_effects, name, weight_by_id, _without, rob_by_id)
                val, lo, hi = re_pool["value"], re_pool["ci_low"], re_pool["ci_high"]
                value_source, method = "pooled", "random_effects"
                prov = list(re_pool["provenance"]) or prov
                n_studies = re_pool["k"]
                also_cited = list(re_pool["without_uncertainty"])
                pooling = {k: v for k, v in re_pool.items()
                           if k not in ("value", "ci_low", "ci_high", "provenance")}
                pooling["min_studies"] = RE_MIN_STUDIES
                if _grey_obs:
                    _ctx = pool_weighted(_grey_obs, weight_by_id)
                    if _ctx:
                        params_context[name] = {
                            "value": _ctx["value"], "ci_low": _ctx["ci_low"],
                            "ci_high": _ctx["ci_high"], "n_reports": _ctx["n_studies"],
                            "provenance": _ctx["provenance"], "grey": True,
                            "reason": "field-reported; not pooled (random-effects pool of "
                                      "peer-reviewed studies)",
                        }
            else:
                # Règle 1 : sans socle revu par les pairs, la grise ne poole pas du tout.
                _weights = dict(weight_by_id)
                if _grey_obs:
                    if len(_obs) >= max(1, int(min_peer_studies)):
                        # Règle 2 : elle entre, mais avec un poids plafonné.
                        for _o in _grey_obs:
                            _gid = int(_o["article_id"])
                            _weights[_gid] = min(float(_weights.get(_gid) or grey_weight_cap),
                                                 float(grey_weight_cap))
                        _obs = _obs + _grey_obs
                    else:
                        _ctx = pool_weighted(_grey_obs, weight_by_id)
                        if _ctx:
                            params_context[name] = {
                                "value": _ctx["value"], "ci_low": _ctx["ci_low"],
                                "ci_high": _ctx["ci_high"], "n_reports": _ctx["n_studies"],
                                "provenance": _ctx["provenance"], "grey": True,
                                "reason": "field-reported; not pooled (no peer-reviewed basis)",
                            }
                # `_weights` reste LOCAL au paramètre : plafonner globalement ferait fuiter
                # le plafond d'un paramètre sur les suivants.
                pooled = pool_weighted(_obs, _weights)
                # ── UNE règle pour tous les paramètres ───────────────────────────
                # Le pool n'était retenu qu'à partir de DEUX études, alors qu'une valeur
                # écrite par la passe narrative sur les 25 articles les plus pertinents
                # était retenue quel que soit le nombre d'études. Un paramètre mesuré par UNE
                # étude ne survivait donc que si le modèle avait aussi deviné un nombre, et
                # c'était le nombre DEVINÉ qui était gardé, pas l'observation.
                # Une observation réelle vaut mieux qu'une estimation narrative : le pool est
                # autoritaire dès une étude, sans intervalle inventé, et `n_studies` le dit.
                if pooled and pooled["n_studies"] >= 1:
                    val, lo, hi = pooled["value"], pooled["ci_low"], pooled["ci_high"]
                    value_source = "pooled"
                    method = "weighted_mean" if pooled["n_studies"] >= 2 else "single_study"
                    # Pourquoi pas une méta-analyse : trop peu d'études disent leur
                    # incertitude. Le nombre qui en a une est dit, et le seuil.
                    pooling = {"method": method, "k_with_uncertainty": len(_effects),
                               "min_studies": RE_MIN_STUDIES,
                               "reason": "fewer_studies_with_uncertainty",
                               # Les études pèsent à égalité : le score bibliométrique a
                               # quitté les poids. Une observation grise reste plafonnée.
                               "weights": {"role": "equal_except_grey_cap",
                                           "n_unweighted": pooled.get("n_unscored", 0),
                                           "unweighted": "median_of_weighted"},
                               # L'intervalle est la dispersion des études (moyenne ± 1.96
                               # écart-type), pas un IC 95 % de la moyenne.
                               "interval": "study_spread"}
                    # L'IC du pool est moyenne ± 1.96·écart-type : sur une dispersion
                    # inter-études large il descend sous zéro, ce qui n'a de sens pour
                    # AUCUNE de ces grandeurs (R0, durées, létalité sont ≥ 0).
                    if lo is not None and lo < 0.0:
                        lo = 0.0
                    if pooled["provenance"]:
                        prov = pooled["provenance"]
                    n_studies = max(n_studies, pooled["n_studies"])

        if val is None:
            continue  # ni valeur LLM ni pool numérique → paramètre ignoré
        unit = str(blk.get("unit") or "")[:32]
        if name == "cfr":
            # Déjà ramenée en proportion (`_normalise_cfr_block`, avant le pooling) : une
            # valeur au-dessus de 1 n'arrive plus ici, et rien n'est borné à 1.0, qui
            # voulait dire 100 % de décès (audit A6-16). La borne reste une garde.
            val = min(max(val, 0.0), 1.0)
            lo = min(max(lo, 0.0), 1.0) if lo is not None else None
            hi = min(max(hi, 0.0), 1.0) if hi is not None else None
        for i in [*prov, *also_cited]:
            if i not in cited:
                cited.append(i)
        params[name] = {
            "value": val, "ci_low": lo, "ci_high": hi,
            "unit": unit,
            # Une méta-analyse compte les études qu'elle a mises en commun, pas le nombre
            # que la passe narrative avait annoncé.
            "n_studies": (n_studies if method == "random_effects"
                          else max(n_studies, len(prov))),
            # D'où vient la VALEUR : du pool pondéré des observations par étude, ou de
            # l'estimation narrative du modèle sur les articles reproduits. Les deux
            # n'ont pas le même statut, et rien ne les distinguait.
            "value_source": value_source,
            # Et COMMENT elle a été mise en commun : random_effects, weighted_mean,
            # single_study ou narrative ; `pooling` en donne le détail.
            "method": method,
            "provenance": prov,
        }
        if pooling is not None:
            params[name]["pooling"] = pooling
        if method == "random_effects" and pooling is not None:
            # L'échelle de l'intervalle, que l'ensemble SEIR tire sur elle
            # (`params_to_distributions`), l'intervalle de prédiction (affiché), et
            # l'intervalle dans lequel la projection tire (`draw_low`, `draw_high`), que
            # l'onglet SEIR affiche aussi : les deux disent la même chose.
            params[name]["scale"] = pooling["scale"]
            params[name]["pi_low"] = pooling["pi_low"]
            params[name]["pi_high"] = pooling["pi_high"]
            params[name]["draw_low"] = pooling["draw_low"]
            params[name]["draw_high"] = pooling["draw_high"]
    applicable = bool(raw.get("applicable")) and bool(params)
    disease = None
    if raw.get("population_disease"):
        disease = (str(raw.get("population_disease")).strip()[:120]) or None
    # `params_context` n'est JAMAIS passé à params_to_distributions : c'est du contexte
    # de terrain à afficher, pas une entrée de simulation.
    return {"applicable": applicable, "disease": disease, "params": params,
            "params_context": params_context, "cited": cited, "normalisation": notes}


def params_to_distributions(params) -> dict:
    """Bloc `params` (cf. `normalize_extracted_parameters`) → dict d'entrée pour
    `simulate_ensemble` : `ParamDist(moyenne, intervalle)` quand un intervalle est
    disponible, sinon la valeur seule. Pur ; les paramètres non consommés par le modèle
    sont inoffensifs.

    Quel intervalle : pour une méta-analyse à effets aléatoires, celui de TIRAGE que le
    pool a calculé (`draw_low`, `draw_high`, cf. `random_effects_pool`) : où tomberait le
    paramètre d'un cadre de plus, tau2 compris, sur la loi normale ; son IC sinon (un
    paramètre sans tau2 ni erreur type, une valeur saisie à la main). L'IC dit où est la
    MOYENNE des études, et tirer en lui écrasait la bande de la projection ; l'intervalle de
    prédiction affiché (t à k-2 degrés de liberté) couvre 0.03 à 184 pour trois études
    d'un R0 de 2.4, inutilisable pour projeter. Avant la méta-analyse, le tirage se faisait
    dans moyenne ± 1.96 écarts-types entre études."""
    out: dict = {}
    for name, blk in (params or {}).items():
        if not isinstance(blk, dict):
            continue
        val = _num_or_none(blk.get("value"))
        if val is None:
            continue
        lo = _num_or_none(blk.get("ci_low"))
        hi = _num_or_none(blk.get("ci_high"))
        # Un intervalle de méta-analyse à effets aléatoires est symétrique sur son échelle
        # (log, logit) et se tire sur elle ; tout autre reste une normale en clair. Une
        # valeur saisie à la main n'a plus d'échelle ni d'intervalle de tirage (api/seir.py
        # les retire) : son intervalle se lit tel qu'écrit.
        scale = blk.get("scale") if blk.get("scale") in ("log", "logit") else "linear"
        if scale != "linear":
            d_lo, d_hi = _num_or_none(blk.get("draw_low")), _num_or_none(blk.get("draw_high"))
            if d_lo is not None and d_hi is not None and d_hi > d_lo:
                lo, hi = d_lo, d_hi
        if lo is not None and hi is not None and hi > lo:
            out[name] = ParamDist(mean=val, ci_low=lo, ci_high=hi, scale=scale)
        else:
            out[name] = val
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Contexte : population par géographie + pooling numérique pondéré par la qualité
# ─────────────────────────────────────────────────────────────────────────────
# Estimations de population (ordre de grandeur, ~2024) par intitulé géographique
# libre, pour dériver un DÉFAUT de projection du scénario au lieu d'un 1e6 fixe. Les
# alias Romandie/Léman restent cohérents avec data_connectors._REGION_COORDS.
_GEO_POPULATION: dict[str, float] = {
    "world": 8_000_000_000, "global": 8_000_000_000, "worldwide": 8_000_000_000, "monde": 8_000_000_000,
    # NB: pas de clé « eu » - c'est le participe passé du verbe avoir, qui apparaît
    # dans n'importe quel titre français (« ont eu ») et ancrait la projection sur
    # 449 millions d'habitants. Les formes non ambiguës suffisent.
    "europe": 745_000_000, "european union": 449_000_000, "union européenne": 449_000_000,
    "ue": 449_000_000,
    "africa": 1_400_000_000, "afrique": 1_400_000_000, "asia": 4_700_000_000, "asie": 4_700_000_000,
    "north america": 600_000_000, "south america": 435_000_000, "latin america": 660_000_000,
    "oceania": 45_000_000, "middle east": 380_000_000,
    "france": 68_000_000, "switzerland": 8_800_000, "suisse": 8_800_000,
    "united states": 335_000_000, "united states of america": 335_000_000, "usa": 335_000_000, "u.s.": 335_000_000,
    "united kingdom": 67_000_000, "uk": 67_000_000, "england": 56_000_000, "royaume-uni": 67_000_000,
    "germany": 84_000_000, "allemagne": 84_000_000, "italy": 59_000_000, "italie": 59_000_000,
    "spain": 48_000_000, "espagne": 48_000_000, "canada": 40_000_000, "china": 1_410_000_000, "chine": 1_410_000_000,
    "india": 1_430_000_000, "inde": 1_430_000_000, "brazil": 215_000_000, "brésil": 215_000_000,
    "japan": 124_000_000, "japon": 124_000_000, "australia": 26_000_000, "australie": 26_000_000,
    "netherlands": 17_700_000, "pays-bas": 17_700_000, "belgium": 11_700_000, "belgique": 11_700_000,
    "sweden": 10_500_000, "norway": 5_500_000, "denmark": 5_900_000, "austria": 9_100_000, "autriche": 9_100_000,
    "portugal": 10_300_000, "greece": 10_400_000, "poland": 37_700_000, "ireland": 5_100_000, "irlande": 5_100_000,
    "geneva": 500_000, "geneve": 500_000, "genève": 500_000, "grand geneve": 1_050_000, "grand genève": 1_050_000,
    "vaud": 815_000, "lausanne": 815_000, "valais": 350_000, "sion": 350_000,
    "neuchatel": 175_000, "neuchâtel": 175_000, "fribourg": 325_000, "jura": 73_000,
    "romandie": 2_000_000, "suisse romande": 2_000_000, "swiss romande": 2_000_000,
    "french-speaking switzerland": 2_000_000, "lake geneva region": 1_100_000,
    "leman": 1_100_000, "léman": 1_100_000,
}


def population_for_geography(geo_label) -> float | None:
    """Estimation de population pour un intitulé géographique libre (pays/région/monde),
    ou None si inconnu. Insensible à la casse ; teste le libellé ENTIER puis chaque
    segment séparé par virgule/slash/point-virgule (ex. « France, Europe » → France).
    PAS de sous-chaîne (éviter « us » ⊂ « australia »). PUR."""
    if not geo_label:
        return None
    raw = str(geo_label).strip().lower()
    if not raw:
        return None
    segs = [raw]
    for sep in (",", "/", ";", "|"):
        raw = raw.replace(sep, ",")
    segs += [s.strip() for s in raw.split(",")]
    for c in segs:
        if c and c in _GEO_POPULATION:
            return float(_GEO_POPULATION[c])
    return None


def population_for_geography_in_text(text) -> tuple[float, str] | None:
    """Cherche DANS un texte libre (titre / requête d'un scénario) le meilleur intitulé
    géographique connu et renvoie (population, libellé), ou None. On préfère la zone la
    plus LOCALE citée (plus petite population) : « … en suisse romande » → Romandie (2M)
    plutôt que « suisse » (8.8M) ou « monde ». Correspondance par MOTS (frontières de
    mots après normalisation accents/séparateurs → espaces) pour éviter les collisions
    de sous-chaîne. PUR - sert à ancrer la projection SEIR sur la géographie du scénario,
    car le corpus d'un sujet épidémique est international (géographie modale ≈ « world »)."""
    t = _norm_ascii(text)
    if not t:
        return None
    padded = f" {t} "
    best: tuple[float, str] | None = None
    for label, pop in _GEO_POPULATION.items():
        lab = _norm_ascii(label)
        if lab and f" {lab} " in padded:
            if best is None or pop < best[0]:
                best = (float(pop), label)
    return best


def pool_weighted(observations, weight_by_id=None) -> dict | None:
    """Agrège des observations PAR ÉTUDE ``{"article_id", "value"}`` en une estimation :
    moyenne pondérée + intervalle = moyenne ± 1.96·écart-type pondéré. Cet intervalle est la
    DISPERSION des études, pas un IC 95 % de la moyenne : il est nommé ainsi partout où il
    est montré (`api/pooling.py`, l'onglet SEIR).
    Poids = ``weight_by_id[article_id]`` (> 0). L'appelant donne le MÊME poids à toutes les
    études revues par les pairs : le score bibliométrique a quitté les poids (voir le
    commentaire en tête de module), et seul le plafond de la littérature grise abaisse un
    poids. Une étude sans poids (absent, nul) prend la MÉDIANE des poids du même pool, ni
    favorisée ni pénalisée ; aucun poids donné, tous valent 1.0 (moyenne simple). Renvoie
    ``{value, ci_low, ci_high, n_studies, provenance, n_unscored}`` ou None si aucune
    observation numérique valide. PUR."""
    pts: list[tuple[float, float | None, int | None]] = []
    for o in observations or []:
        if not isinstance(o, dict):
            continue
        v = _num_or_none(o.get("value"))
        if v is None:
            continue
        try:
            aid: int | None = int(o.get("article_id"))
        except (TypeError, ValueError):
            aid = None
        # None = pas de score : comblé plus bas par la médiane des études notées.
        w = _pool_weight(aid, weight_by_id)
        pts.append((v, w, aid))
    if not pts:
        return None
    # Une ÉTUDE = un article, pas une observation. Un même article peut fournir plusieurs
    # observations d'un paramètre (plusieurs sous-populations, plusieurs vagues, ou tout
    # simplement la même valeur répétée par l'extraction) : les compter séparément
    # pondérait cet article à proportion de sa bavardise et gonflait `n_studies`.
    # Mesuré : 3 observations à 2.0 issues du MÊME article + 1 observation à 6.0 d'un
    # autre donnaient 3.00 sur « 4 études » là où les deux études valent 4.00.
    # On agrège donc d'abord PAR article (moyenne des observations, poids inchangé),
    # puis on pool entre articles. Les observations sans article_id restent distinctes :
    # rien ne permet de les rattacher les unes aux autres.
    _by_article: dict[int, list[float]] = {}
    _order: list[int] = []
    _weight: dict[int, float | None] = {}
    _anon: list[tuple[float, float | None, None]] = []
    for _v, _w, _a in pts:
        if _a is None:
            _anon.append((_v, _w, None))
            continue
        if _a not in _by_article:
            _by_article[_a] = []
            _order.append(_a)
            _weight[_a] = _w
        _by_article[_a].append(_v)
    pts = [(sum(_by_article[a]) / len(_by_article[a]), _weight[a], a) for a in _order] + _anon
    # Une étude sans score : la médiane des études notées de CE pool, ni favorisée ni
    # pénalisée ; aucune notée : 1.0 pour toutes, la moyenne simple.
    _scored = [w for _v, w, _a in pts if w is not None]
    _fill = statistics.median(_scored) if _scored else 1.0
    n_unscored = sum(1 for _v, w, _a in pts if w is None)
    pts = [(v, w if w is not None else _fill, a) for v, w, a in pts]
    sw = sum(w for _v, w, _a in pts)
    if sw <= 0:
        return None
    mean = sum(v * w for v, w, _a in pts) / sw
    if len(pts) >= 2:
        var = sum(w * (v - mean) ** 2 for v, w, _a in pts) / sw
        sd = math.sqrt(max(var, 0.0))
    else:
        sd = 0.0
    prov: list[int] = []
    for _v, _w, a in pts:
        if a is not None and a not in prov:
            prov.append(a)
    return {
        "value": mean,
        "ci_low": (mean - _Z * sd) if sd > 0 else None,
        "ci_high": (mean + _Z * sd) if sd > 0 else None,
        "n_studies": len(pts),
        "provenance": prov,
        "n_unscored": n_unscored,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Random-effects meta-analysis of a parameter (R0, durations, case fatality)
# ─────────────────────────────────────────────────────────────────────────────
# The weighted mean above treats the spread BETWEEN studies as the uncertainty of
# their mean: its interval is the mean +/- 1.96 standard deviations of the study values,
# whatever each study's own precision. A parameter whose studies say how sure they are (a
# confidence interval, a standard deviation and a sample size, an interquartile range) is
# pooled instead as a meta-analysis: each study weighted by its precision, the between-study
# variance tau2 by DerSimonian-Laird, the Hartung-Knapp-Sidik-Jonkman interval and a
# prediction interval (`meta_analysis.pool_effects`, the method of api/pooling.py).
#
#   - the scale: R0 and the durations are strictly positive and skewed, so they are pooled
#     as logarithms; a proportion (the case fatality) as a logit. The pooled value, its
#     interval and the prediction interval are taken back to the natural scale, where they
#     are asymmetric and never leave the parameter's domain;
#   - one study is one paper: a paper giving several estimates enters with their
#     inverse-variance mean and the variance of its MOST precise estimate, so it never weighs
#     more than its best single estimate (the same sample reported twice is not two studies);
#   - the RISK OF BIAS is a sensitivity analysis, never the weights: the pool is run again
#     without the studies a reviewer judged at high risk (RoB 2 high, ROBINS serious or
#     critical), and reported beside the main estimate with how far it moves it. The
#     judgement is the human one, by domains, from the study's own tool
#     (`api/risk_of_bias.py`); a proposal no one has validated does not count, and where
#     nothing is validated the analysis says so rather than guessing. The bibliometric
#     score that used to serve as weights and as this analysis is gone from both (audit
#     extraction_rob-2, analysis_synthesis-6): it measured how a paper is published, not
#     how it was conducted;
#   - under `RE_MIN_STUDIES` studies with an uncertainty, the weighted mean stays, and
#     the parameter says it was pooled that way, and why;
#   - what a study's spread means depends on the parameter (`observation_effect`): the SD,
#     IQR or range of a duration describes the cases it was measured on, so SD / sqrt(n) is
#     the standard error of their mean; an R0's SD or range describes estimates (a
#     posterior, several settings), never n cases, so only its interval or stated SE count;
#     a proportion's standard error is binomial, from its n.

#: Studies WITH an uncertainty needed for a random-effects pool; under it, the
#: weighted mean (`pool_weighted`), labelled as such.
RE_MIN_STUDIES = 3
#: The proportions, pooled on the logit scale; every other extracted parameter is strictly
#: positive (R0, durations in days) and pooled on the log scale.
_LOGIT_FIELDS = _FRACTION_FIELDS
#: The durations measured on individual cases (an incubation period per patient, a serial
#: interval per transmission pair): the only parameters whose SD, IQR or range is the
#: spread of n individual values, so the only ones whose standard error is SD / sqrt(n),
#: with the SD from an IQR or a range by Wan et al. (2014).
_INDIVIDUAL_DURATION_FIELDS = frozenset((
    "serial_interval_days", "incubation_period_days", "infectious_period_days",
    "immunity_duration_days",
))
#: What the bounds of one observation can be: a confidence (or credible) interval, an
#: interquartile range, or the minimum and maximum.
INTERVAL_KINDS = ("ci", "iqr", "range")
#: How the standard error of a study can be obtained (which apply depends on the parameter,
#: cf. `observation_effect`).
SE_SOURCES = ("ci", "interval_assumed_ci95", "se", "sd_n", "iqr_n_wan", "range_n_wan",
              "binomial_n", "combined")
_NORMAL = NormalDist()
#: The largest argument `math.exp` takes without overflowing a double (exp(709.78) is
#: the largest finite one): a back-transform is clamped there, never raised.
_EXP_MAX = 709.0


def pooling_scale(field: str) -> str:
    """The scale a parameter is pooled on: "logit" for a proportion, "log" otherwise."""
    return "logit" if field in _LOGIT_FIELDS else "log"


def _logit(p: float) -> float:
    return math.log(p / (1.0 - p))


def _expit(y: float) -> float:
    """The inverse logit, overflow-safe: exp is only ever taken of a non-positive number,
    which underflows to 0 at worst, so a logit of -1000 is 0.0 and one of 1000 is 1.0."""
    if y >= 0:
        return 1.0 / (1.0 + math.exp(-y))
    e = math.exp(y)
    return e / (1.0 + e)


def _exp_clamped(y: float) -> float:
    """exp, clamped below overflow: a huge log-scale bound gives a huge finite number, never
    an OverflowError (nor an infinity, which no JSON answer can carry)."""
    return math.exp(min(y, _EXP_MAX))


def _back(scale: str, y: float) -> float:
    """From the analysis scale back to the parameter's own. Never raises: a study's bound
    y +/- 1.96 se with a huge delta-method SE (a case fatality of 0.00001 with an interval
    of 0 to 0.02) must not take every parameter down with it."""
    if scale == "logit":
        return _expit(y)
    return _exp_clamped(y)


def _positive(v) -> float | None:
    f = _num_or_none(v)
    return f if f is not None and f > 0 else None


def _sample_size(v) -> int | None:
    """A sample size: a whole number of at least 1 (a float that is one is accepted)."""
    f = _num_or_none(v)
    if f is None or f < 1 or not float(f).is_integer():
        return None
    return int(f)


def z_for_level(level) -> float:
    """The normal quantile of a two-sided interval at `level` percent (a fraction such as 0.9
    is read as 90 percent). Absent or unreadable: 95 percent."""
    lv = _num_or_none(level)
    if lv is not None and 0 < lv < 1:
        lv *= 100.0
    if lv is None or not 50.0 <= lv < 100.0:
        lv = 95.0
    return _NORMAL.inv_cdf(0.5 + lv / 200.0)


def wan_sd_from_iqr(q1: float, q3: float, n: int) -> float | None:
    """The standard deviation from the first and third quartiles of `n` values (Wan, Wang,
    Liu and Tong, BMC Medical Research Methodology 2014, 14:135):
    (q3 - q1) / (2 * Phi^-1((0.75 n - 0.125) / (n + 0.25)))."""
    if n < 2 or not q3 > q1:
        return None
    eta = 2.0 * _NORMAL.inv_cdf((0.75 * n - 0.125) / (n + 0.25))
    return (q3 - q1) / eta if eta > 0 else None


def wan_sd_from_range(a: float, b: float, n: int) -> float | None:
    """The standard deviation from the minimum and maximum of `n` values (Wan et al. 2014):
    (b - a) / (2 * Phi^-1((n - 0.375) / (n + 0.25)))."""
    if n < 2 or not b > a:
        return None
    xi = 2.0 * _NORMAL.inv_cdf((n - 0.375) / (n + 0.25))
    return (b - a) / xi if xi > 0 else None


def observation_effect(o: dict, field: str) -> dict | None:
    """One observation on the analysis scale with its standard error: ``{y, se, se_from}``,
    or None when it carries no usable uncertainty (or its value is outside the scale's
    domain). PURE.

    The standard error is obtained, in this order, by what the parameter allows:

      - every parameter, first ``ci``: from a confidence (or credible) interval at its
        level, 95 percent when none is given, as (f(hi) - f(lo)) / (2 z) on the analysis
        scale f, or by the delta method from (hi - lo) / (2 z) when a bound is outside f's
        domain (a symmetric interval of a small R0 crossing zero);
      - every parameter, ``interval_assumed_ci95``: the same, from bounds whose kind the
        extraction did not say (the extractions written before it was asked), read as a 95
        percent interval and named so;
      - every parameter, ``se``: a standard error given as such;
      - a duration measured on individual cases only (`_INDIVIDUAL_DURATION_FIELDS`):
        ``sd_n``, a standard deviation and the sample size, SD / sqrt(n); then
        ``iqr_n_wan``, ``range_n_wan``, an interquartile range or a range and the sample
        size, the standard deviation by Wan et al. (2014), then SD / sqrt(n);
      - a proportion (the case fatality, a vaccine efficacy) only: ``binomial_n``, its
        sample size, the binomial variance of its logit, 1 / x + 1 / (n - x) with x = n p
        (0.5 added to each cell at 0 or n). Never SD / sqrt(n) nor Wan: the SD or range of
        a proportion is that of several estimates (regions, periods), not of n cases;
      - R0 (and any population-level parameter): nothing else. Its SD is already the
        spread of an estimate (a posterior, a bootstrap) and its range a range of
        estimates; divided by sqrt(n cases) they gave standard errors so small that one
        study took nearly all the weight. Such a study is cited, without an uncertainty.

    A natural-scale standard error goes to the analysis scale by the delta method: divided
    by the value on the log scale, by p (1 - p) on the logit scale. Bounds that do not
    contain the value are a misreading and are not used."""
    scale = pooling_scale(field)
    v = _num_or_none(o.get("value"))
    if v is None:
        return None
    n = _sample_size(o.get("n"))
    individual = field in _INDIVIDUAL_DURATION_FIELDS
    if scale == "log":
        if v <= 0:
            return None
        y = math.log(v)
        deriv = v                                   # d(exp y)/dy at the value
        f, f_ok = math.log, (lambda x: x > 0)
    else:
        if not 0.0 <= v <= 1.0:
            return None
        if v in (0.0, 1.0):
            if n is None:
                return None
            x = v * n
            a, b = x + 0.5, n - x + 0.5
            return {"y": math.log(a / b), "se": math.sqrt(1.0 / a + 1.0 / b), "se_from": "binomial_n"}
        y = _logit(v)
        deriv = v * (1.0 - v)
        f, f_ok = _logit, (lambda x: 0.0 < x < 1.0)
    lo, hi = _num_or_none(o.get("ci_low")), _num_or_none(o.get("ci_high"))
    kind = str(o.get("interval") or "").strip().lower() or None
    if kind not in INTERVAL_KINDS:
        kind = None
    bounds = lo is not None and hi is not None and lo < hi and lo <= v <= hi
    se: float | None = None
    how: str | None = None
    if bounds and kind in (None, "ci"):
        z = z_for_level(o.get("level") if kind == "ci" else None)
        se = ((f(hi) - f(lo)) / (2.0 * z) if f_ok(lo) and f_ok(hi)
              else (hi - lo) / (2.0 * z) / deriv)
        how = "ci" if kind == "ci" else "interval_assumed_ci95"
    if se is None and (s := _positive(o.get("se"))) is not None:
        se, how = s / deriv, "se"
    if scale == "logit":
        # A proportion: the binomial standard error from its n, and nothing from its SD,
        # IQR or range (the spread of several estimates, not of n cases).
        if se is None and n is not None:
            x = v * n
            if 0.0 < x < n:
                se, how = math.sqrt(1.0 / x + 1.0 / (n - x)), "binomial_n"
    elif individual:
        # A duration measured on n individual cases: its SD, IQR or range is theirs.
        if se is None and n is not None and n >= 2 and (sd := _positive(o.get("sd"))) is not None:
            se, how = sd / math.sqrt(n) / deriv, "sd_n"
        if se is None and bounds and n is not None and kind in ("iqr", "range"):
            sd = wan_sd_from_iqr(lo, hi, n) if kind == "iqr" else wan_sd_from_range(lo, hi, n)
            if sd is not None:
                se, how = sd / math.sqrt(n) / deriv, f"{kind}_n_wan"
    # R0 and any population-level parameter: an interval or a stated SE, nothing else.
    if se is None or not math.isfinite(se) or se <= 0.0:
        return None
    return {"y": y, "se": se, "se_from": how}


def study_effects(observations, field: str) -> tuple[list[dict], list[dict]]:
    """The studies of a parameter: (those with an effect and its standard error, those
    without), one per paper. PURE.

    A paper with several estimates enters with their inverse-variance mean and the standard
    error of its most precise one: it never weighs more than its best single estimate,
    because the same sample reported twice (or by two passes of the extraction) is not two
    studies. Its estimates without an uncertainty are then set aside; a paper with none
    goes to the second list, with the mean of its values. An observation without
    `article_id` is a study of its own."""
    order: list[tuple] = []
    by_key: dict[tuple, dict] = {}
    for o in observations or []:
        if not isinstance(o, dict):
            continue
        v = _num_or_none(o.get("value"))
        if v is None:
            continue
        try:
            aid: int | None = int(o.get("article_id"))
        except (TypeError, ValueError):
            aid = None
        key = ("article", aid) if aid is not None else ("observation", len(order))
        if key not in by_key:
            by_key[key] = {"article_id": aid, "values": [], "effects": []}
            order.append(key)
        by_key[key]["values"].append(v)
        eff = observation_effect(o, field)
        if eff is not None:
            by_key[key]["effects"].append(eff)
    with_se: list[dict] = []
    without: list[dict] = []
    for key in order:
        st = by_key[key]
        effs = st["effects"]
        if not effs:
            without.append({"article_id": st["article_id"],
                            "value": sum(st["values"]) / len(st["values"])})
            continue
        ws = [1.0 / (e["se"] ** 2) for e in effs]
        y = sum(w * e["y"] for w, e in zip(ws, effs, strict=True)) / sum(ws)
        hows = {e["se_from"] for e in effs}
        with_se.append({"article_id": st["article_id"], "y": y,
                        "se": min(e["se"] for e in effs),
                        "se_from": hows.pop() if len(hows) == 1 else "combined",
                        "n_estimates": len(effs)})
    return with_se, without


def _pool_weight(aid, weight_by_id) -> float | None:
    """A study's pooling weight when it has one (a positive finite number), else None. It is
    no longer a judgement of the study: the caller gives every peer-reviewed study the same
    weight, and only the grey-literature cap lowers one (see the comment at the top)."""
    if aid is None or not weight_by_id:
        return None
    try:
        q = float(weight_by_id.get(aid))
    except (TypeError, ValueError):
        return None
    return q if math.isfinite(q) and q > 0 else None


#: The judgements that take a study OUT of the sensitivity analysis: what each tool calls a
#: study whose result may well be wrong because of how it was conducted.
HIGH_RISK_JUDGEMENTS = frozenset(("high", "serious", "critical"))


def rob_of(aid, rob_by_id) -> str | None:
    """The risk of bias a REVIEWER validated for this study, else None. A proposal nobody
    has read is not a judgement: the caller passes only validated ones
    (`api.risk_of_bias.rob_summary`, `article_judgement`). PURE."""
    if aid is None or not rob_by_id:
        return None
    j = rob_by_id.get(aid)
    return str(j).strip().lower() or None if isinstance(j, str) and j.strip() else None


def _rob_sensitivity(effects, field, rob_by_id, main_value) -> dict:
    """The pool run again WITHOUT the studies a reviewer judged at high risk of bias: the
    standard sensitivity analysis of a systematic review. Returns how far the estimate
    moves, or why the analysis could not be run (nothing judged yet, nothing at high risk,
    too few studies left). Never weights anything by a judgement: a study is in or out.
    PURE."""
    scale = pooling_scale(field)
    judged = [(s, rob_of(s["article_id"], rob_by_id)) for s in effects]
    n_judged = sum(1 for _s, j in judged if j)
    kept = [s for s, j in judged if j not in HIGH_RISK_JUDGEMENTS]
    dropped = [s["article_id"] for s, j in judged if j in HIGH_RISK_JUDGEMENTS]
    out = {"role": "sensitivity", "rule": "without the studies judged at high risk of bias",
           "n_judged": n_judged, "n_studies": len(effects), "n_dropped": len(dropped),
           "dropped": dropped, "judgement": "validated_by_a_reviewer"}
    if not n_judged:
        return out | {"available": False, "reason": "no_validated_judgement"}
    if not dropped:
        return out | {"available": False, "reason": "no_study_at_high_risk"}
    if len(kept) < 2:
        return out | {"available": False, "reason": "fewer_than_two_studies_left"}
    q = pool_effects([s["y"] for s in kept], [s["se"] ** 2 for s in kept])
    value = _back(scale, q["mu"])
    lo, hi = q["ci"]
    return out | {"available": True, "value": value, "ci_low": _back(scale, lo),
                  "ci_high": _back(scale, hi), "k": q["k"],
                  "shift_pct": (value - main_value) / main_value * 100.0 if main_value else None}


def random_effects_pool(effects: list[dict], field: str, weight_by_id=None,
                        without_uncertainty: list[dict] | None = None,
                        rob_by_id=None) -> dict:
    """Random-effects meta-analysis of the studies `effects` (from `study_effects`, at least
    two). Returns the pooled value with its 95% interval (Hartung-Knapp-Sidik-Jonkman) and
    95% prediction interval on the parameter's scale, the heterogeneity (Q, I2, tau2 on the
    analysis scale), each study with its own interval, its weight and the risk of bias a
    reviewer gave it, and the RISK-OF-BIAS sensitivity analysis. PURE.

    Each study is weighted by its precision alone: 1 / (v + tau2). Nothing about how the
    paper is published enters the weights. The sensitivity analysis (`_rob_sensitivity`)
    runs the same pool without the studies a reviewer judged at high risk of bias, and says
    how far the estimate moves; where nothing is validated it says that instead
    (`available: false`), and never falls back on a bibliometric score."""
    scale = pooling_scale(field)
    ys = [s["y"] for s in effects]
    vs = [s["se"] ** 2 for s in effects]
    p = pool_effects(ys, vs)
    lo, hi = p["ci"]
    studies = []
    for s, wt in zip(effects, p["weights_pct"], strict=True):
        studies.append({
            "article_id": s["article_id"],
            "value": _back(scale, s["y"]),
            "ci_low": _back(scale, s["y"] - _Z * s["se"]),
            "ci_high": _back(scale, s["y"] + _Z * s["se"]),
            "se": s["se"], "se_from": s["se_from"],
            "weight_pct": wt,
            "rob": rob_of(s["article_id"], rob_by_id),
        })
    value = _back(scale, p["mu"])
    # What the SEIR projection draws from (`params_to_distributions`): where the parameter of
    # one more setting would fall, mu +/- 1.96 sqrt(tau2 + se^2) on the analysis scale, the
    # normal quantile where the reported prediction interval takes t on k-2 degrees of
    # freedom (12.7 at k = 3: unusable to project). `se` is the Hartung-Knapp-Sidik-Jonkman
    # standard error of the pooled estimate (pool_effects' `se`, never below the
    # DerSimonian-Laird one), the one of the reported interval. Never narrower than that
    # interval: at small k its t on k-1 degrees of freedom can be wider than the normal
    # bound (three studies of R0: CI 1.10 to 5.29, normal bound 1.23 to 4.70), and a new
    # setting is no surer than the mean of the studies.
    draw_half = max(_Z * math.sqrt(p["tau2"] + p["se"] ** 2), (hi - lo) / 2.0)
    left_out = list(without_uncertainty or [])
    return {
        "method": "random_effects",
        "value": value,
        "ci_low": _back(scale, lo), "ci_high": _back(scale, hi),
        "pi_low": _back(scale, p["pi"][0]) if p["pi"] else None,
        "pi_high": _back(scale, p["pi"][1]) if p["pi"] else None,
        "draw_low": _back(scale, p["mu"] - draw_half),
        "draw_high": _back(scale, p["mu"] + draw_half),
        "draw": "normal_tau2_se_hksj_at_least_ci",
        "k": p["k"],
        "scale": scale,
        "heterogeneity": {"Q": p["Q"], "df": p["df"], "p": p["p_Q"], "I2": p["I2"],
                          "tau2": p["tau2"], "band": heterogeneity_band(p["I2"])},
        "weights": "inverse_variance_random_effects",
        "risk_of_bias": _rob_sensitivity(effects, field, rob_by_id, value),
        "studies": studies,
        "se_from": {how: sum(1 for st in studies if st["se_from"] == how)
                    for how in SE_SOURCES if any(st["se_from"] == how for st in studies)},
        "n_interval_assumed": sum(1 for st in studies if st["se_from"] == "interval_assumed_ci95"),
        "without_uncertainty": [s["article_id"] for s in left_out if s.get("article_id") is not None],
        "n_without_uncertainty": len(left_out),
        "provenance": [s["article_id"] for s in effects if s["article_id"] is not None],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Le SEIR comme SOUS-MODÈLE : quelles variables prédictives il DÉRIVE
# ─────────────────────────────────────────────────────────────────────────────
# Deux classifications PURES d'une variable (par son nom / machine_name) :
#   • `seir_feature_column` : la variable est une SORTIE du sous-modèle (compartiments
#     S/E/I/R/D et flux : incidence, prévalence, cumul, décès, susceptibles, exposés,
#     rétablis) → renvoie la colonne du connecteur SEIR qui la remplit automatiquement.
#     La variable RESTE une feature, mais sa valeur vient du modèle.
#   • `is_seir_parameter` : la variable est un PARAMÈTRE du sous-modèle (R0/Rt, CFR/IFR,
#     incubation, période infectieuse, intervalle sériel, durée d'immunité, taux de
#     transmission/contact/guérison…) → un input de simulation, PAS une feature.
# Vocabulaire EN+FR couvrant la famille SEIR+. On ne teste que NOM + machine_name (courts,
# contrôlés), jamais la définition libre, pour éviter les faux positifs. La reclassification
# n'a lieu QUE sur un scénario épidémique (SEIR applicable), ce qui borne fortement le
# risque de capturer une covariable externe légitime.
SEIR_OUTPUT_COLUMNS = (
    "seir_incidence", "seir_prevalence", "seir_cumulative", "seir_deaths",
    "seir_susceptible", "seir_exposed", "seir_recovered",
)


def _norm_ascii(text) -> str:
    """Minuscule, sans accents, séparateurs → espaces (snake_case et texte libre
    convergent). Pur."""
    import re as _re
    import unicodedata as _ud
    s = _ud.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii").lower()
    return _re.sub(r"[^a-z0-9]+", " ", s).strip()


# Ordre = PRIORITÉ (première correspondance gagne) : décès → rétablis → exposés → cumul →
# incidence → prévalence. Ainsi « décès cumulés » vise seir_deaths, « incidence cumulée »
# et « infectés au total » visent seir_cumulative, « cas actifs » vise seir_prevalence.
# Vocabulaire EN+FR, forme ASCII espacée.
_SEIR_OUTPUT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("seir_deaths",      ("death", "deaths", "deces", "mortalit", "fatalit", "fatal",
                          "cumulative death", "number of deaths")),
    ("seir_recovered",   ("recovered", "recovery", "removed", "immune", "immunis", "immunity",
                          "immunite", "gueri", "retabli", "convalescent", "seroconvert")),
    ("seir_exposed",     ("exposed", "expose", "latent", "latently", "incubating",
                          "presymptomatic", "presymptomatique", "pre symptomatic")),
    ("seir_susceptible", ("susceptible", "susceptibles", "at risk population", "population a risque",
                          "non immun", "non immunise")),
    ("seir_cumulative",  ("cumulative", "cumul", "cumule", "attack rate", "taux d attaque",
                          "total case", "total cases", "total infection", "total infections",
                          "cas totaux", "infections totales", "final size", "taille finale",
                          "ever infected", "deja infecte")),
    ("seir_incidence",   ("incidence", "incident", "new case", "new cases", "new infection",
                          "new infections", "nouveaux cas", "nouvelle infection",
                          "nouvelles infections", "daily case", "daily cases", "daily infection",
                          "cas quotidien", "cas journalier", "reported case", "confirmed case",
                          "notified case", "cas confirme", "cas notifie", "cas declare",
                          "cas rapporte", "infection rate", "taux d infection",
                          "taux d incidence", "notification rate")),
    ("seir_prevalence",  ("prevalence", "prevalent", "active case", "active cases", "cas actif",
                          "infectious", "infectieux", "currently infected", "actuellement infecte",
                          "infected individual", "infected population", "personnes infectees",
                          "nombre d infecte", "symptomatic case", "cas symptomatique",
                          "active infection", "en cours d infection")),
)


def seir_feature_column(text) -> str | None:
    """Colonne de sortie du sous-modèle SEIR qu'une variable prédictive DÉSIGNE
    (incidence/prévalence/cumul/décès), ou None si aucune. PUR."""
    t = _norm_ascii(text)
    if not t:
        return None
    for col, keys in _SEIR_OUTPUT_KEYWORDS:
        if any(k in t for k in keys):
            return col
    return None


# Paramètres du sous-modèle SEIR+. Tokens COURTS non ambigus en MOT ENTIER (r0, rt, reff,
# cfr, ifr) ; expressions distinctives en sous-chaîne (EN+FR). On NE capture PAS les taux
# gérés HORS du modèle (vaccination, quarantaine, mobilité…) : ce sont des covariables
# externes légitimes, pas des paramètres consommés par la simulation.
_SEIR_PARAM_WORDS: frozenset[str] = frozenset({"r0", "rt", "reff", "cfr", "ifr"})
_SEIR_PARAM_SUBSTR: tuple[str, ...] = (
    "reproduction", "reproductif", "reproductive",
    "transmission rate", "transmission coefficient", "taux de transmission",
    "contact rate", "taux de contact",
    "case fatality", "infection fatality", "fatality rate", "letalite",
    "recovery rate", "taux de guerison", "removal rate",
    "incubation",
    "latent period", "periode de latence",
    "infectious period", "periode infectieuse", "periode de contagiosite", "duree de contagiosite",
    "serial interval", "intervalle seriel",
    "generation time", "generation interval", "temps de generation", "intervalle de generation",
    "immunity duration", "duree d immunite", "duree de l immunite",
    "waning", "immunite decroissante",
)


def is_seir_parameter(text) -> bool:
    """True si la variable est un PARAMÈTRE du sous-modèle SEIR (R0/CFR/incubation/
    intervalle sériel…) - un input de simulation, jamais une feature du prédicteur. PUR."""
    t = _norm_ascii(text)
    if not t:
        return False
    if set(t.split()) & _SEIR_PARAM_WORDS:
        return True
    return any(k in t for k in _SEIR_PARAM_SUBSTR)
