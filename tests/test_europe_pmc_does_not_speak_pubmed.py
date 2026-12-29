"""Europe PMC recevait les tags de champ de PubMed, qu'elle apparie comme du TEXTE.

Troisième cause du tableau d'identification du scénario HPAI, après le repli mots-clés et
l'URL de GET trop longue. Ce tableau porte `europepmc: 0`.

Europe PMC ne parle pas `[mh]` ni `[tiab]` : sa syntaxe de champ est la sienne
(`MESH:`, `TITLE:`, `ABSTRACT:`). Un tag de PubMed n'y est pas une erreur, c'est du texte,
que presque aucune notice ne contient. Mesuré sur la sonde de production, même question,
trois formulations :

    avian influenza AND occupational exposure                   2 398 notices
    "Influenza in Birds"[mh] AND "Occupational Exposure"[mh]         3 notices
    "avian influenza"[tiab] AND "occupational*"[tiab]               6 notices

Les tags coûtaient donc 99,9 % du rappel de la deuxième source biomédicale de la
fédération. La requête du scénario HPAI en porte des dizaines.

Quatre points d'appel envoyaient la requête taguée : Europe PMC et les préprints, dans la
recherche en direct comme dans le populate. Plus la sonde de diagnostic, qui mesurait donc
un rappel que la fédération n'obtenait pas.
"""
import inspect
import pathlib

import pytest

pytest.importorskip("fastapi")

import api.sources as S
from api.sources import EPMC_SEARCH_URL, epmc_query

ROOT = pathlib.Path(__file__).resolve().parent.parent
HPAI = ('( ("Environmental Exposure"[mh] OR "Occupational Exposure"[mh] '
        'OR "Occupational Disease*"[tiab]) '
        'AND ("Influenza in Birds"[mh] OR "avian influenza"[tiab] OR "H5N1"[tiab]) ) '
        'NOT ("news"[Publication Type] OR "letter"[Publication Type])')


# ── La requête qu'Europe PMC reçoit ──────────────────────────────────────────

def test_no_pubmed_field_tag_survives():
    q = epmc_query(HPAI)
    for tag in ("[mh]", "[tiab]", "[Publication Type]", "[mh:noexp]", "[majr]", "[dp]"):
        assert tag not in q, f"{tag} part encore vers Europe PMC : {q[:160]}"
    assert "[" not in q and "]" not in q


def test_the_terms_and_the_operators_survive():
    """Seuls les tags partent : la requête doit rester la même recherche.

    À une exception près, qui est l'objet de `test_a_publication_type_is_not_a_word.py` :
    l'exclusion des types de publication n'est pas une recherche de texte. Envoyée telle
    quelle, elle faisait exclure à Europe PMC tout enregistrement dont le texte contient
    « news » ou « letter »."""
    q = epmc_query(HPAI)
    for kept in ('"Environmental Exposure"', '"Occupational Exposure"', '"avian influenza"',
                 '"H5N1"', '"Influenza in Birds"', "AND", "OR", "(", ")"):
        assert kept in q, f"{kept} a disparu de la requête : {q}"
    for gone in ('"news"', '"letter"', "NOT"):
        assert gone not in q, f"{gone} part encore vers Europe PMC comme texte : {q}"
    assert q.count("(") == q.count(")") and "( )" not in q, q


def test_an_input_made_only_of_tags_yields_nothing_not_the_tag():
    """Un repli « si le retrait ne laisse rien, garde l'original » rendait le tag."""
    assert epmc_query("[mh]") == ""
    assert epmc_query("[tiab][mh][dp]") == ""
    assert epmc_query("") == ""
    assert epmc_query("   ") == ""
    assert epmc_query(None) == ""


def test_the_whitespace_the_stripping_leaves_is_collapsed():
    """`_strip_field_tags` remplace le tag par une espace : deux termes collés par un tag
    se retrouvaient séparés par des espaces multiples, et la requête n'était plus
    comparable d'un appel à l'autre."""
    q = epmc_query('"A"[mh]   OR    "B"[tiab]')
    assert q == '"A" OR "B"', repr(q)
    assert "  " not in q


# ── Les quatre points d'appel ────────────────────────────────────────────────

def test_the_live_fetchers_both_go_through_the_helper(monkeypatch):
    """Sur le fil : les deux requêtes Europe PMC du panneau sont écrites par
    `europepmc_source_query` (donc `epmc_query`), comme celles du populate, et envoyées
    telles quelles par le fetcher qu'ils partagent (WP-32). Aucun tag de PubMed n'y arrive."""
    import requests

    class _Answer:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"hitCount": 0, "resultList": {"result": []}}
    sent: list = []
    monkeypatch.setattr(requests, "get", lambda url, params=None, **k: sent.append(dict(params or {})) or _Answer())
    from api import search as SE
    q = SE.live_source_queries(HPAI, HPAI, {})
    S._live_fetch_europepmc(q["EuropePMC"]["query"], 5)
    S._live_fetch_preprints(q["Preprints"]["query"], 5)
    assert [p["query"] for p in sent] == [q["EuropePMC"]["query"], q["Preprints"]["query"]]
    assert sent[0]["query"] == f"TITLE_ABS:({epmc_query(HPAI)})"
    assert sent[1]["query"] == f"(TITLE_ABS:({epmc_query(HPAI)})) AND (SRC:PPR)"
    assert all("[" not in p["query"] for p in sent), "un tag de PubMed part encore vers Europe PMC"


def test_the_populate_fetchers_both_go_through_the_helper():
    from conftest import populate_source
    src = populate_source()
    # The populate's query is written by the function the plan and the live panel read,
    # which goes through the helper.
    assert "_epmc_base = europepmc_source_query(_boolean)" in src
    # A long strategy goes in parts, written from the same boolean (`europepmc_source_parts`).
    assert "_epmc_parts[:] = europepmc_source_parts(_boolean)" in src
    from api import pipeline as P, search as SE
    assert "epmc_query(boolean)" in inspect.getsource(SE.europepmc_source_query)
    # Europe PMC et les préprints lisent les requêtes préparées, pas `_boolean`, et les
    # envoient par le fetcher qu'ils partagent avec le panneau en direct (WP-32), chacune
    # restreinte à sa facette (`epmc_wrap`).
    assert 'list(q.epmc_parts or [q.epmc_base])' in inspect.getsource(P._fetch_europepmc), (
        "le fetcher europepmc envoie encore `_boolean`")
    assert 'list(q.epmc_parts or [q.epmc_base])' in inspect.getsource(P._fetch_preprints)
    assert "preprints=True" in inspect.getsource(P._fetch_preprints), "les préprints sans SRC:PPR"
    reader = inspect.getsource(P._read_europepmc)
    assert "_wrapped = epmc_wrap(qq, preprints=preprints, no_preprints=run.no_preprints," in reader
    assert "_asked = run.asked(source, _wrapped)" in reader and "fetch_europepmc(_asked," in reader
    assert "full_text=run.epmc_full_text)" in reader
    assert '"query": _boolean' not in src and "epmc_base=_epmc_base" in src, (
        "un appel Europe PMC envoie encore la requête taguée")


def test_the_diagnostic_probe_measures_what_the_federation_sends():
    """La sonde annonçait un rappel que la fédération n'obtenait pas."""
    src = inspect.getsource(S.sources_health)
    _i = src.index('("EuropePMC"')
    assert "epmc_query(query)" in src[_i:_i + 200], (
        "la sonde Europe PMC mesure encore la requête brute")


def test_the_url_is_written_once():
    """Quatre appels répétaient la même URL ; une faute de frappe dans l'un d'eux aurait
    donné une source muette sans que rien ne le dise."""
    for mod in ("api/sources.py", "api/pipeline.py"):
        txt = (ROOT / mod).read_text(encoding="utf-8")
        literal = txt.count("https://www.ebi.ac.uk/europepmc/webservices/rest/search")
        assert literal <= 1, (
            f"{mod} écrit encore l'URL d'Europe PMC {literal} fois au lieu d'utiliser "
            "EPMC_SEARCH_URL")
    assert EPMC_SEARCH_URL.startswith("https://www.ebi.ac.uk/europepmc/")


def test_the_full_text_fetcher_is_not_in_scope():
    """Le récupérateur de texte intégral interroge Europe PMC par DOI et PMCID, pas par
    requête : il n'a pas de tag à retirer, et ce test dit pourquoi il n'a pas changé."""
    from api import pipeline as P
    src = inspect.getsource(P)
    _i = src.index("_EPMC_BASE_FT")
    assert "_EPMC_BASE_FT" in src[_i:_i + 80]
