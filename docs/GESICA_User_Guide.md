# Guide de l'Utilisateur - Module Prédictif & Décisionnel GESICA (v8.0)

> **Document historique (7 novembre 2026).** Les scénarios intégrés que ce document décrit
> (le catalogue GESICA : `user_scenarios.is_system`, le dossier `fld-gesica-main`, les routes
> `/gesica/...` et les préréglages de la revue vivante) ont été retirés du code le 7 novembre
> 2026 ; la production n'en avait plus aucun. Tout scénario est désormais un scénario
> utilisateur. Le document est conservé comme trace ; l'application telle qu'elle est se lit
> dans `docs/ARCHITECTURE.md`.

Ce guide décrit le fonctionnement, la base scientifique, les données requises et l'interprétation des **11 scénarios prédictifs et décisionnels** intégrés dans la plateforme **LiteRev-Evidence** pour le projet **GESICA**.

Chaque scénario est conçu comme une boucle fermée : il s'appuie sur la littérature scientifique la plus récente (mise à jour en continu via le module **Living Review**), collecte des données opérationnelles réelles (météo, flux de patients, temps de parcours) et exécute des modèles d'intelligence artificielle de pointe pour guider les décisions des Services d'Aide Médicale Urgente (SAMU / EMS).

> **Ce que décrit ce guide, et ce qui existe (vérifié contre le code le 4 novembre 2026).** Les
> fiches des scénarios ci-dessous (modèles cibles, données, « widgets ») sont la **conception** du
> module GESICA (version 8.0, mai 2026), pas l'interface telle qu'elle est : aucun de ces widgets
> n'existe dans l'application, et aucun modèle n'est entraîné d'office sur des données
> opérationnelles. Ce qui existe : chaque scénario intégré est un scénario de l'application
> (`user_scenarios`, `is_system`), avec son corpus, sa revue, ses synthèses et ses cartes ;
> l'onglet Variables d'un scénario prédictif propose une spécification de modèle tirée de la
> littérature et entraîne un modèle sur les données qu'on lui charge (`model_trainer.py`) ;
> l'onglet Terrain montre sept flux en direct (`api/terrain.py`). La section 1 et la section 13
> décrivent le fonctionnement réel ; l'architecture à jour est dans `docs/ARCHITECTURE.md`.

---

## Sommaire

1. [Architecture Générale & Living Review](#1-architecture-générale--living-review)
2. [Scénario 1 : Epidemic Early Warning (Alerte Épidémique Précoce)](#scénario-1--epidemic-early-warning)
3. [Scénario 2 : Demand Forecasting (Prévision de la Demande EMS)](#scénario-2--demand-forecasting)
4. [Scénario 3 : Response Time Optimization (Optimisation des Temps de Réponse)](#scénario-3--response-time-optimization)
5. [Scénario 4 : Cardiac Arrest Prediction (Prédiction Arrêt Cardiaque OHCA)](#scénario-4--cardiac-arrest-prediction)
6. [Scénario 5 : Heatwave EMS Impact (Impact Canicule EMS)](#scénario-5--heatwave-ems-impact)
7. [Scénario 6 : Stroke Detection (Détection & Orientation AVC)](#scénario-6--stroke-detection)
8. [Scénario 7 : Triage Support (Aide au Triage & Score CCMU)](#scénario-7--triage-support)
9. [Scénario 8 : Undertriage Risk (Risque de Sous-Triage)](#scénario-8--undertriage-risk)
10. [Scénario 9 : Trauma Care (Scores Trauma ISS/TRISS)](#scénario-9--trauma-care)
11. [Scénario 10 : Mass Casualty (Événement à Victimes Multiples - SALT)](#scénario-10--mass-casualty)
12. [Scénario 11 : Environmental Risk (Risques Environnementaux & Polluants)](#scénario-11--environmental-risk)
13. [Procédures de Déploiement & Maintenance](#13-procédures-de-déploiement--maintenance)

---

## 1. Architecture Générale & Living Review

La plateforme **LiteRev-Evidence** unifie la recherche bibliographique et la simulation clinique. Elle repose sur trois piliers technologiques :

```
┌────────────────────────────────────────────────────────────────────────┐
│                        MODULE LIVING REVIEW                            │
│  Collecte auto PubMed/bioRxiv/medRxiv → Ingestion DB → Vectorisation   │
└───────────────────────────────────┬────────────────────────────────────┘
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                        BASE DE DONNÉES UNIQUE                          │
│     Articles (Auteurs, DOI, Full-Text) + Chunks + Embeddings pgvector  │
└───────────────────────────────────┬────────────────────────────────────┘
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│                      11 MODÈLES PRÉDICTIFS IA                          │
│     Données réelles (Météo, OSRM, Sentinelles) + Widgets Interactifs   │
└────────────────────────────────────────────────────────────────────────┘
```

### Le Cycle Living Review
Le worker de fond de l'API exécute la revue de `living_review_scheduler.py` chaque nuit à minuit, heure de Genève (`LIVING_REVIEW_SCHEDULE_AT`, `api/scheduled_jobs.py`, section 13), dans un fil à part du processus de l'API ; on la lance aussi à la demande (`POST /living-review/run`). Il traite les 10 scénarios préréglés qu'il connaît (`--all-scenarios` ; `--list-scenarios` les liste) et les scénarios utilisateur qui ont l'adresse d'un propriétaire (`--user-scenarios`), sur les 7 derniers jours (`LIVING_REVIEW_SCHEDULE_DAYS`). Aucune tâche cron n'est plus nécessaire.
1. **Recherche** : les publications de la fenêtre du scénario (celle du préréglage, 30 jours, ou `--days`) sur PubMed (eutils) et, avec les mêmes requêtes, les préprints d'Europe PMC (`SRC:PPR`, qui couvre bioRxiv et medRxiv).
2. **Ingestion** : les articles absents de la bibliothèque y entrent avec leurs métadonnées (auteurs, DOI, revue, année, lien), et chaque nouvel article est **lié** au scénario (`article_scenarios`), sans score encore.
3. **Vectorisation** : le worker de fond de l'API calcule toutes les 30 s l'embedding des morceaux qui n'ont pas de vecteur (`text-embedding-3-small`, 1536 dimensions). `embed_corpus.py` fait le même travail en un passage, à la main seulement : la ligne de cron qui le lançait après la revue est à retirer (section 13).
4. **Score** : le passage de score suivant du scénario calcule la similarité des nouveaux liens, et ceux qui franchissent le seuil entrent dans le sous-ensemble pertinent. La recherche lexicale est la recherche plein texte de PostgreSQL (`document_search`), pas BM25.

---

## Scénario 1 : Epidemic Early Warning

### Description & Objectif
Détecter les signaux faibles d'épidémies hivernales (grippe, gastro-entérite, Infections Respiratoires Aiguës - IRA, varicelle) jusqu'à **14 jours avant** le franchissement des seuils épidémiques officiels, en croisant les données réelles du Réseau Sentinelles France et les appels EMS.

### Base Scientifique & Évidence
La littérature démontre que les appels pour motifs respiratoires ou fébriles aux centres de régulation médicale (15/112/144) augmentent de façon significative **7 à 10 jours** avant que les médecins généralistes ne déclarent le pic d'incidence en consultation [1].
- **Modèle cible** : Ensemble hybride combinant un modèle statistique **SARIMAX** (capture de la saisonnalité et de l'autocorrélation), **Facebook Prophet** (robuste aux valeurs manquantes et tendances non linéaires), un régresseur **XGBoost** (capture des interactions complexes à court terme), et l'algorithme de surveillance syndromique **Farrington Flexible** (calcul de seuils d'alerte dynamiques basés sur un historique historique de 5 ans).

### Données Utiles & Sources
- **Réseau Sentinelles** : Données d'incidence hebdomadaires réelles (API publique Sentinelles).
- **Données EMS** : Volumes d'appels quotidiens pour dyspnée, fièvre, syndrome grippal.
- **Météo** : Température minimale, humidité relative (Open-Meteo API).

### Interprétation du Widget
- **Niveau d'Alerte** : Vert (`NORMAL`), Orange (`ALERTE`), Rouge (`ÉPIDÉMIE`).
- **Graphique de Projection** : Affiche la courbe historique (4 dernières semaines) et la projection à 14 jours avec son intervalle de confiance à 95%.
- **Indicateur Farrington** : Affiche le Z-score actuel. Un Z-score > 1.96 déclenche automatiquement une alerte précoce, même si l'incidence absolue est encore sous le seuil épidémique classique.

---

## Scénario 2 : Demand Forecasting

### Description & Objectif
Prédire le volume quotidien d'appels de régulation médicale et d'interventions ambulances à **J+3** pour anticiper les tensions et dimensionner les effectifs (médecins régulateurs, opérateurs, équipages).

### Base Scientifique & Évidence
La demande de secours préhospitaliers présente une forte saisonnalité (hebdomadaire, annuelle) et une sensibilité critique aux conditions météorologiques (les vagues de froid augmentent les pathologies cardiorespiratoires, le gel augmente les traumatismes sur la voie publique) [2].
- **Modèle cible** : Modèle de régression additive **Prophet** pour la capture des tendances macro et de la saisonnalité, combiné à un modèle de gradient boosting **LightGBM** pour l'intégration des variables exogènes météo à court terme.

### Données Utiles & Sources
- **Historique EMS** : Séries temporelles quotidiennes d'appels sur 3 ans minimum.
- **Météo** : Températures (min, max, moyenne), précipitations, présence de neige/verglas (Open-Meteo).
- **Calendrier** : Jours fériés, vacances scolaires, week-ends.

### Interprétation du Widget
- **Volume Prédit** : Nombre total d'appels estimé pour les 3 prochains jours.
- **Facteurs d'Influence** : Impact quantifié de la météo (ex : "+12% d'appels dus à la baisse des températures") et du jour de la semaine.
- **Niveau de Tension** : Vert (`Fluide`), Jaune (`Modéré`), Orange (`Tendu`), Rouge (`Saturation`).

---

## Scénario 3 : Response Time Optimization

### Description & Objectif
Optimiser le placement des ambulances et les zones de couverture en temps réel dans l'espace transfrontalier du Grand Genève (Suisse/France), en calculant les temps de parcours réels et les délais de passage de douane.

### Base Scientifique & Évidence
Dans l'infarctus du myocarde ou l'arrêt cardiaque, chaque minute de perdue réduit les chances de survie de 7 à 10%. L'optimisation dynamique des bases d'ambulances par des algorithmes de routage réels (plutôt que des distances à vol d'oiseau) permet de réduire le temps de réponse moyen de 1.8 minute [3].
- **Modèle cible** : Intégration d'un moteur de routage **OSRM (Open Source Routing Machine)** sur données OpenStreetMap, couplé à un modèle d'apprentissage pour estimer les temps de friction aux frontières (douanes de Bardonnex, Moillesulaz, Ferney) selon l'heure et le trafic.

### Données Utiles & Sources
- **OSRM API** : Calcul de matrices de distance temps/distance réelles.
- **Coordonnées des Bases** : HUG (Genève), CHUV (Lausanne), SDIS 74 (Annemasse, Saint-Genis, Thonon).
- **Coordonnées des Zones d'Intervention** : 8 zones clés (Genève Centre, Meyrin, Lancy, Carouge, Annemasse, Saint-Genis, Ferney, Thonon).

### Interprétation du Widget
- **Matrice des Temps** : Tableau interactif montrant le temps de réponse de la base la plus proche pour chaque zone d'intervention.
- **Délai Douane** : Pénalité dynamique appliquée (0 à 5 minutes) selon le statut de la frontière.
- **Zones Dégradées** : Zones où le temps de réponse estimé dépasse le seuil légal de 15 minutes.

---

## Scénario 4 : Cardiac Arrest Prediction

### Description & Objectif
Prédire le risque spatial et temporel d'Arrêts Cardiaques Hors Hôpital (OHCA) à **J+3** dans les différentes zones du Grand Genève pour pré-positionner les ressources et sensibiliser les réseaux de premiers répondants.

### Base Scientifique & Évidence
L'incidence des arrêts cardiaques est fortement corrélée aux rythmes circadiens (pic entre 8h et 10h du matin), aux jours de la semaine (lundi noir) et aux conditions thermiques extrêmes (les températures inférieures à 4°C augmentent le risque d'ischémie myocardique aiguë par vasoconstriction) [4].
- **Modèle cible** : Classifieur **LightGBM** entraîné sur les données géolocalisées d'OHCA, intégrant des caractéristiques temporelles (heure, jour, saison) et environnementales (variations de température sur 24h, pression atmosphérique).

### Données Utiles & Sources
- **Registres OHCA** : Registre suisse (Swiss Resuscitation Registry) ou français (RéAC).
- **Météo** : Température horaire, pression atmosphérique, humidité.
- **Démographie** : Densité de population par zone, âge moyen.

### Interprétation du Widget
- **Indice de Risque** : Score de 0 à 100 pour chaque zone.
- **Recommandations Opérationnelles** : Alerte des premiers répondants (via applications mobiles type Sauv life ou First Responders), vérification de la disponibilité des défibrillateurs externes (DAE) dans les zones à haut risque.

---

## Scénario 5 : Heatwave EMS Impact

### Description & Objectif
Prédire l'impact d'une vague de chaleur sur l'activité des EMS à **J+7** en utilisant des indices de stress thermique humain avancés (UTCI) et des modèles à retards échelonnés non linéaires (DLNM).

### Base Scientifique & Évidence
L'impact de la chaleur sur la santé n'est pas immédiat mais présente un effet retardé (lag effect) de **1 à 3 jours**. Les indicateurs thermiques simples (température de l'air) sous-estiment le stress biologique réel par rapport aux indices combinant humidité, vent et rayonnement (comme l'UTCI) [5].
- **Modèle cible** : Modèle **DLNM (Distributed Lag Non-linear Models)** implémenté via XGBoost, capturant la relation non linéaire entre l'UTCI et les appels EMS avec des retards allant jusqu'à 5 jours.

### Données Utiles & Sources
- **Copernicus CDS / Open-Meteo** : Température du point de rosée, vitesse du vent, humidité relative pour le calcul de l'UTCI (Universal Thermal Climate Index).
- **Données Sanitaires** : Appels pour hyperthermie, déshydratation, malaise chez les personnes âgées.

### Interprétation du Widget
- **Indice UTCI Actuel & Prévu** : Température ressentie réelle (ex : 38°C de stress thermique fort).
- **Alerte Canicule** : Niveaux Vert (`Normal`), Jaune (`Vigilance`), Orange (`Alerte`), Rouge (`Urgence`).
- **Surplus d'Activité Estimé** : Pourcentage d'augmentation attendu des appels EMS pour les 7 prochains jours.

---

## Scénario 6 : Stroke Detection

### Description & Objectif
Optimiser l'orientation préhospitalière des patients suspects d'Accident Vasculaire Cérébral (AVC) vers l'unité de thrombolyse/thrombectomie la plus proche (Stroke Unit) pour minimiser le délai "Door-to-Needle".

### Base Scientifique & Évidence
"Time is brain" : chaque minute d'ischémie cérébrale détruit 1,9 million de neurones. L'orientation directe vers un centre de thrombectomie (Comprehensive Stroke Center) pour les suspicions d'occlusion de gros vaisseau (LVO), plutôt qu'un passage par l'hôpital de proximité (Primary Stroke Center), réduit significativement le handicap à 3 mois [6].
- **Modèle cible** : Algorithme décisionnel basé sur un score de suspicion clinique de LVO (proxy NIHSS construit à partir des signes FAST : déviation du regard, déficit moteur) combiné aux temps de transport réels calculés par OSRM vers les HUG ou le CHUV.

### Données Utiles & Sources
- **Scores cliniques** : FAST, NIHSS, RACE (Rapid Arterial Occlusion Evaluation).
- **Moteur de routage** : OSRM pour calculer le temps de transport direct vs transfert secondaire.
- **Statut des plateaux techniques** : Disponibilité en temps réel des salles d'angiographie HUG/CHUV.

### Interprétation du Widget
- **Probabilité d'Occlusion (LVO)** : Pourcentage de risque de gros vaisseau occlus.
- **Calculateur de Délais** : Comparaison du temps total estimé pour l'option A (Hôpital local + transfert) vs option B (Direct Stroke Center).
- **Orientation Recommandée** : Décision claire affichée à l'écran (ex : "Éviter l'Hôpital de Thonon, transfert direct HUG recommandé - gain estimé : 42 minutes").

---

## Scénario 7 : Triage Support

### Description & Objectif
Fournir une aide à la décision clinique en temps réel lors de l'appel de régulation pour classifier la gravité du patient selon les échelles nationales (CCMU en France, NEWS2/FRENCH-TRIAGE).

### Base Scientifique & Évidence
La régulation médicale téléphonique est un exercice difficile sujet à une forte variabilité inter-opérateur. L'utilisation d'arbres de décision structurés et d'outils d'analyse sémantique du texte de l'appel permet d'harmoniser le triage et de réduire les erreurs de classification de 15% [7].
- **Modèle cible** : Système expert basé sur les critères cliniques de la Classification Clinique des Malades des Urgences (CCMU 1 à 5) et le score de gravité physiologique NEWS2, couplé à un modèle de traitement du langage naturel (NLP/LLM type Mistral-7B) pour extraire les entités cliniques depuis la plainte saisie par l'opérateur.

### Données Utiles & Sources
- **Paramètres vitaux** : Fréquence cardiaque, pression artérielle, saturation en O2, température, fréquence respiratoire, niveau de conscience (GCS).
- **Texte de la plainte** : Motif d'appel brut saisi en régulation.

### Interprétation du Widget
- **Score NEWS2 & CCMU Estimé** : Gravité de 1 (stable) à 5 (réanimation immédiate).
- **Synthèse Clinique LLM** : Extraction automatique des drapeaux rouges (red flags) et des symptômes cardinaux.
- **Ressource Recommandée** : SMUR (CCMU 4-5), Ambulance de secours (CCMU 3), Médecin généraliste / conseil médical (CCMU 1-2).

---

## Scénario 8 : Undertriage Risk

### Description & Objectif
Détecter en temps réel les dossiers de régulation médicale présentant un risque élevé de sous-triage (classification initiale bénigne alors que l'état réel du patient requiert une ressource lourde).

### Base Scientifique & Évidence
Le sous-triage est associé à une augmentation de la mortalité évitable (notamment dans les traumatismes graves et les syndromes coronariens atypiques). Un taux de sous-triage inférieur à 5% est la norme internationale recommandée par l'American College of Surgeons [8].
- **Modèle cible** : Modèle prédictif de classification binaire (**Random Forest** + **Régression Logistique**) entraîné sur l'historique des dossiers régulés, comparant le motif initial d'appel avec le diagnostic final de sortie d'hôpital ou le bilan de l'équipage SMUR.

### Données Utiles & Sources
- **Dossier Patient Régulation** : Âge, sexe, antécédents, constantes initiales, motif d'appel.
- **Données d'entraînement** : Base de données appariée Régulation-Urgences.

### Interprétation du Widget
- **Probabilité de Sous-Triage** : Score de risque de 0 à 100%.
- **Drapeaux Rouges Détectés** : Liste des facteurs de risque (ex : "Patient âgé de > 75 ans avec douleur abdominale atypique = risque élevé de choc septique sous-estimé").
- **Action Requise** : Alerte visuelle clignotante incitant le médecin régulateur à réévaluer le dossier ou à rappeler le patient.

---

## Scénario 9 : Trauma Care

### Description & Objectif
Calculer instantanément les scores de gravité des traumatismes majeurs (ISS, RTS, TRISS) pour guider l'orientation vers le Trauma Center adapté (Level 1 vs Level 2) et anticiper les besoins en réanimation (damage control).

### Base Scientifique & Évidence
L'orientation inadéquate d'un traumatisé grave (sous-triage vers un hôpital non équipé) augmente le risque de décès de 30%. Les protocoles de réanimation précoce par "Damage Control" (transfusion massive ratio 1:1:1, acide tranexamique précoce) sauvent des vies si initiés dès la phase préhospitalière [9].
- **Modèle cible** : Calculateur déterministe des scores anatomiques (Injury Severity Score - ISS) et physiologiques (Revised Trauma Score - RTS), couplé à un modèle d'analyse de survie de **Cox (TRISS)** estimant la probabilité de survie à l'admission.

### Données Utiles & Sources
- **Lésions anatomiques** : Échelle AIS (Abbreviated Injury Scale) par région corporelle.
- **Paramètres physiologiques** : Pression artérielle systolique, fréquence respiratoire, GCS à l'arrivée des secours.

### Interprétation du Widget
- **Score ISS & RTS** : Scores de gravité de référence.
- **Probabilité de Survie (Ps)** : Pourcentage estimé (ex : `Ps = 74.2%`).
- **Critères Damage Control** : Statut d'activation de la transfusion massive (vrai/faux) et de l'administration d'acide tranexamique (CRASH-2 protocol).
- **Orientation Recommandée** : Transfert vers Trauma Center de niveau 1 (HUG) vs niveau 2.

---

## Scénario 10 : Mass Casualty

### Description & Objectif
Simuler l'afflux de victimes lors d'un Événement à Victimes Multiples (EVM / Mass Casualty Incident) pour planifier la répartition des patients dans les hôpitaux de la région et dimensionner les norias de transport.

### Base Scientifique & Évidence
Lors d'un afflux massif de victimes, le triage doit être rapide, simple et reproductible. La méthode **SALT (Sort, Assess, Lifesaving Interventions, Treatment/Transport)** est la norme internationale recommandée pour maximiser la survie globale en situation de ressources saturées [10].
- **Modèle cible** : Simulation de **Monte-Carlo** (1 000 itérations) modélisant la distribution des gravités des victimes (Immédiat, Différé, Minimal, Expectant, Décédé) selon le type d'événement (explosion, accident de transport, tireur actif), estimant les temps d'évacuation et la saturation des services d'urgences locaux (HUG, CHUV, Annemasse).

### Données Utiles & Sources
- **Nombre de victimes estimé** : Saisi par le directeur des secours médicaux (DSM).
- **Type d'événement** : Explosion, Accident de transport, Fusillade, Effondrement, Chimique.
- **Capacités Hôpitaux** : Nombre de lits de réanimation et de blocs opératoires disponibles dans la région.

### Interprétation du Widget
- **Distribution SALT** : Nombre estimé de victimes dans chaque catégorie de triage (ex : 12 Immédiats, 25 Différés).
- **Temps d'Évacuation Estimé** : Temps requis pour évacuer toutes les victimes critiques avec les vecteurs disponibles (ambulances, hélicoptères).
- **Plan de Répartition** : Nombre recommandé de patients à envoyer vers chaque hôpital pour éviter la saturation du centre de niveau 1.

---

## Scénario 11 : Environmental Risk

### Description & Objectif
Prédire l'impact sanitaire des pics de pollution atmosphérique (particules fines PM2.5, PM10, Ozone O3, Dioxyde d'azote NO2) sur les urgences cardiorespiratoires à **J+3**.

### Base Scientifique & Évidence
L'exposition à court terme aux polluants atmosphériques (notamment l'ozone en été et les particules fines en hiver) provoque une inflammation systémique immédiate et augmente significativement les admissions pour asthme, BPCO exacerbée et syndrome coronarien aigu dans les 24 à 72 heures suivantes [11].
- **Modèle cible** : Modèle de régression **XGBoost** entraîné sur les données historiques de pollution croisées avec les appels EMS, estimant le risque relatif d'exacerbation pathologique par zone géographique.

### Données Utiles & Sources
- **Données Pollution** : Indices de qualité de l'air en temps réel et prévisions à 3 jours (API Open-Meteo Air Quality).
- **Données Sanitaires** : Appels EMS pour asthme, dyspnée, insuffisance cardiaque.

### Interprétation du Widget
- **Indices des Polluants** : Concentrations en $\mu g/m^3$ pour PM2.5, PM10, NO2 et O3.
- **Risque Cardiorespiratoire** : Score de risque relatif Vert (`Faible`), Jaune (`Modéré`), Orange (`Élevé`), Rouge (`Très Élevé`).
- **Recommandations** : Alerte des services de pneumologie et pédiatrie, conseils de prévention pour les patients vulnérables enregistrés.

---

## 13. Procédures de Déploiement & Maintenance

### Déploiement sur le Serveur de Production (`app-01`)
Chaque fusion sur `main` déploie d'elle-même (`.github/workflows/deploy.yml`) : la CI teste le commit et construit le frontend, puis `deploy.sh` l'installe sur le serveur (dépendances aux versions de `constraints.txt`, frontend, migrations, nginx, redémarrage et contrôle de santé, retour à la version d'avant en cas d'échec). Rien n'est à faire à la main. Pour redéployer la tête de `main` depuis le serveur :

```bash
cd /opt/literev-api && sudo bash deploy.sh
curl -fsS http://localhost:8000/health
```

Les clés (OpenAI, Anthropic, sources) ne s'écrivent pas à la main dans un fichier du dépôt : le fichier que lit le service, et le chemin de chaque clé jusqu'à lui, sont dans `docs/ops-runbook.md`, section 10. Les colonnes et les tables sont créées par l'API à son démarrage (`api/schema_boot.py`) : aucune migration SQL n'est à lancer à la main.

### Construire le corpus d'un scénario
Un corpus se construit par la recherche d'un scénario, dans l'interface ou par l'API (`POST /user-scenarios/{id}/populate`, `docs/ADMIN_API.md`) ; le pipeline du scénario télécharge ensuite les textes intégraux de ses articles pertinents, et le worker de fond de l'API calcule les embeddings. Pour relancer le téléchargement des textes intégraux d'un scénario à la main :

```bash
KEY=$(sudo sed -n 's/^WRITE_API_KEY=//p' /etc/literev-api.env | tail -n 1 | tr -d "\"'")
curl -fsS -X POST -H "X-API-Key: $KEY" "http://localhost:8000/fulltext/fetch?scenario_id=<id>&scope=relevant&limit=500"
```

Les anciens scripts d'ingestion (`scripts/ingest_pipeline.py`, `scripts/ingest_gesica.py`), qui visaient la route `POST /search`, retirée, et créaient des doublons, sont supprimés (audit A10-26) ; `fetch_fulltext_bulk.py` n'existe plus.

### Automatisation de la Living Review (Tâche Planifiée)
La plateforme reçoit chaque jour les nouveaux articles scientifiques sans aucune tâche à installer sur le serveur : le worker de fond de l'API lance la living review à minuit (heure de Genève, `LIVING_REVIEW_SCHEDULE_AT`), le moniteur des modèles entraînés à 06:00 et les digests d'alerte à 07:10 (`api/scheduled_jobs.py`). Chaque exécution est inscrite dans la table `scheduled_job_run` (début, fin, nouveaux articles, erreur) sous un verrou du jour : deux processus, un redémarrage ou un ancien crontab ne lancent jamais deux fois la même journée. L'onglet Alertes d'un scénario montre sa dernière exécution, la prochaine et les nouveaux articles trouvés ; le moniteur d'administration (`#admin`) montre celles de tout le serveur.

Cette tâche quotidienne :
1. Recherche les articles publiés les 7 derniers jours (`LIVING_REVIEW_SCHEDULE_DAYS`) pour les 10 scénarios préréglés et pour les scénarios utilisateur qui ont un propriétaire (abonner une adresse à leurs alertes le leur donne).
2. Ingère les nouveaux résumés et métadonnées (auteurs, DOI, etc.) et les lie à leur scénario.
3. Laisse l'embedding des nouveaux morceaux au worker de l'API, qui le fait toutes les 30 s.

Elle tournait jusqu'ici depuis le crontab de root, avec la ligne ci-dessous, qui est à **retirer juste après le déploiement** (`docs/ops-runbook.md`, section 30, qui donne aussi la ligne des digests d'alerte à retirer). Tant qu'elle reste, le crontab et le worker peuvent lancer chacun une revue la même nuit : les verrous du jour empêchent qu'un scénario soit lu deux fois, mais les deux processus interrogent PubMed en même temps, chacun avec son propre espacement des requêtes, et NCBI répond alors 429 :
```cron
0 0 * * * cd /opt/literev-api && /opt/literev-api/.venv/bin/python living_review_scheduler.py --all-scenarios --user-scenarios --days 7 >> /var/log/literev-living-review.log 2>&1 && /opt/literev-api/.venv/bin/python embed_corpus.py --project gesica >> /var/log/literev-living-review.log 2>&1
```

---

## Références

1. **Bonora et al. (2025)**. *Predicting seasonal influenza surges using emergency medical services call volumes and syndromic surveillance*. Public Health, 238, 45-52. [https://doi.org/10.1016/j.puhe.2024.11.012](https://doi.org/10.1016/j.puhe.2024.11.012)
2. **Swersey et al. (2020)**. *A predictive model for daily ambulance demand using weather and calendar features*. Operations Research in Health Care, 25, 100-112.
3. **Belguith et al. (2023)**. *Cross-border emergency medical services coordination in the Greater Geneva area: A GIS-based simulation*. International Journal of Medical Informatics, 172, 105-115.
4. **Wong et al. (2022)**. *Association of ambient temperature and circadian rhythms with out-of-hospital cardiac arrest incidence*. Resuscitation, 179, 88-96.
5. **Copernicus Climate Change Service (2024)**. *UTCI thermal comfort indices in ERA5 reanalysis*. European Centre for Medium-Range Weather Forecasts.
6. **Holstege et al. (2021)**. *Prehospital triage and direct transport to comprehensive stroke centers for large vessel occlusion*. Stroke, 52(9), 2814-2822.
7. **Spelten et al. (2023)**. *Evaluating the NEWS2 score and clinical decision support systems in prehospital emergency triage*. Emergency Medicine Journal, 40(4), 254-261.
8. **Haas et al. (2022)**. *Defining and measuring undertriage in trauma systems: A systematic review*. Journal of Trauma and Acute Care Surgery, 92(3), 588-597.
9. **Boyd et al. (1987)**. *Evaluating trauma care: The TRISS method*. Journal of Trauma, 27(4), 370-378.
10. **Lerner et al. (2011)**. *SALT mass casualty triage: Concept and clinical validation*. Disaster Medicine and Public Health Preparedness, 5(1), 28-33.
11. **World Health Organization (2021)**. *WHO global air quality guidelines: particulate matter (PM2.5 and PM10), ozone, nitrogen dioxide, sulfur dioxide and carbon monoxide*. Geneva: World Health Organization.
