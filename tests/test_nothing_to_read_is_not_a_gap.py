"""Un article qui n'a rien à lire n'est pas une lacune d'extraction.

Les trois passes payantes qui LISENT un article (le PICO, l'extraction, les concepts) ne
prennent pas n'importe quel article : chacune exige assez de texte, et chacune abandonne
après trois essais. Le panneau de complétude, lui, comptait toute notice pertinente sans
artefact comme un manque à combler, avec un coût par article affiché en face. Il réclamait
donc pour toujours :

  - un PICO sur une notice de 40 caractères de résumé, pertinente dès 30 (ABSTRACT_MIN_CHARS)
    et extractible seulement au-delà de 50 (PICO_MIN_ABSTRACT_CHARS) : l'écart était un
    manque permanent, affiché à un appel de modèle par article ;
  - une extraction sur un article que trois tentatives ont déjà abandonné ;
  - des concepts sur un article sans PICO et sans résumé assez long.

La règle n'est pas recopiée dans le panneau : chaque worker l'écrit là où il vit, en une
fonction pure, et le panneau la LIT. Ces tests pinent les deux moitiés : que la règle soit
bien une seule, et que le panneau compte comme fait ce qu'aucune passe ne produira.
"""
import pytest

pytest.importorskip("fastapi")

import main  # noqa: E402
from api.enrichment import (PICO_MAX_ATTEMPTS, PICO_MIN_ABSTRACT_CHARS,  # noqa: E402
                            pico_extractable_sql)
from api.extraction import extraction_possible_sql  # noqa: E402
from api.knowledge_graph import (CONCEPTS_MAX_ATTEMPTS, CONCEPTS_MIN_ABSTRACT_CHARS,  # noqa: E402
                                 _concepts_annotatable, concepts_annotatable_sql)
from api.scenario_store import ABSTRACT_MIN_CHARS  # noqa: E402

SID = "usr-nothing-to-read"
KEY = {"X-API-Key": "test-write-key"}
#: (id, résumé, essais, a un morceau de texte intégral, pico, attendu lisible par…)
#: Un seul jeu de lignes, lu par le test pur ET par le test en base.
ROWS = (
    # un résumé normal : les trois passes le prennent
    (7601, "x" * 400, 0, False, True,  {"pico", "extraction", "concepts"}),
    # 40 caractères : pertinent (>= 30), mais sous les 50 du PICO et les 80 des deux autres
    (7602, "x" * 40,  0, False, False, set()),
    # 60 caractères : le PICO le prend, les deux autres non (80)
    (7603, "x" * 60,  0, False, False, {"pico"}),
    # aucun résumé, mais le texte intégral est là : seule l'extraction sait le lire
    (7604, None,      0, True,  False, {"extraction"}),
    # un long résumé, mais les trois essais sont épuisés partout
    (7605, "x" * 400, 3, False, True,  set()),
    # pas de résumé du tout et pas de texte : rien ne peut le lire
    (7606, None,      0, False, False, set()),
    # un PICO déjà extrait tient lieu de texte pour les concepts
    (7607, "x" * 40,  0, False, True,  {"concepts"}),
)


def test_the_two_literals_the_panel_used_to_confuse():
    """La frontière du sous-ensemble pertinent et celle du PICO ne sont pas la même, et
    c'est l'écart entre les deux qui faisait un manque permanent."""
    assert ABSTRACT_MIN_CHARS == 30
    assert PICO_MIN_ABSTRACT_CHARS == 50
    assert ABSTRACT_MIN_CHARS < PICO_MIN_ABSTRACT_CHARS


def test_the_rule_is_written_once_per_pass():
    """Chaque prédicat lit la constante de son worker, et aucun ne porte un littéral nu :
    changer un plafond doit atteindre la sélection ET le panneau."""
    pico, extra, conc = (pico_extractable_sql("d"), extraction_possible_sql("d"),
                         concepts_annotatable_sql("d"))
    assert f"> {PICO_MIN_ABSTRACT_CHARS}" in pico and f"< {PICO_MAX_ATTEMPTS}" in pico
    # A stored full-text chunk, read on the flag the database keeps (Cost PR C).
    assert "extraction_attempts" in extra and "d.has_fulltext_chunk" in extra
    assert (f"> {CONCEPTS_MIN_ABSTRACT_CHARS}" in conc
            and f"< {CONCEPTS_MAX_ATTEMPTS}" in conc)
    # Et le panneau les lit, plutôt que d'en garder une copie.
    rows = {o["key"]: o for o in main.OUTPUTS}
    assert pico in (rows["pico"]["done"] or "")
    assert extra in (rows["extraction"]["done"] or "")
    assert conc in (rows["concepts"]["done"] or "")


#: Les garde-fous anti-boucle que le worker d'enrichissement créait dans SON fil, donc
#: après que l'application se mette à servir.
_LATE_COLUMNS = ("pico_attempts", "pico_fulltext_attempted", "abstract_backfill_attempted")


def test_a_column_the_panel_reads_is_created_at_startup(db_conn):
    """Le panneau lit `pico_attempts` depuis que l'illisible n'est plus une lacune, et
    cette colonne naissait dans le fil du worker de fond : une requête qui la lit courait
    contre ce fil et, sur une base neuve, perdait. Le panneau ne tombe pas (il est à
    l'épreuve, cf. test_a_scenario_says_what_it_is_missing), il rend SEPT lignes de
    couverture en « inconnu », parce que l'agrégat entier échoue pour une colonne.

    On le reproduit en retirant les colonnes, puis on vérifie que le DDL de DÉMARRAGE les
    rend. Elles sont remises dans tous les cas : la base du lot est partagée."""
    from sqlalchemy import text
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    sid = f"{SID}-ddl"
    try:
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})
            c.execute(text("INSERT INTO user_scenarios (id, name, query, mode, filters, kind)"
                           " VALUES (:s, 'DDL', 'dengue', 'boolean', '{}', 'review')"),
                      {"s": sid})
            for col in _LATE_COLUMNS:
                c.execute(text(f"ALTER TABLE literature_document DROP COLUMN IF EXISTS {col}"))
        unknown = [o["key"] for o in (main.scenario_outputs(sid, lang="en")["outputs"])
                   if o.get("state") == main.UNKNOWN]
        assert "pico" in unknown and "extraction" in unknown, (
            "la reproduction ne reproduit rien : le panneau répond déjà")
        # Le DDL de DÉMARRAGE les rend, et le prédicat du panneau s'exécute ensuite contre
        # la vraie table. On vérifie le prédicat lui-même et non l'absence totale de ligne
        # « inconnu » : l'agrégat du panneau est UNE requête, qui lit aussi des colonnes
        # créées par d'autres modules, et un fichier de tests qui recrée
        # `literature_document` les emporte (cf. le commentaire de la fixture).
        main._ensure_bibliographic_columns()
        with main.engine.connect() as c:
            present = {r[0] for r in c.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name ="
                " 'literature_document' AND column_name = ANY(:c)"), {"c": list(_LATE_COLUMNS)})}
            assert present == set(_LATE_COLUMNS), f"le DDL de démarrage ne crée que {present}"
            n = c.execute(text(f"SELECT COUNT(*) FILTER (WHERE "
                               f"{pico_extractable_sql('d')}) FROM literature_document d")).scalar()
        assert n is not None, "le prédicat du PICO ne s'exécute pas contre la table"
    finally:
        main._ensure_bibliographic_columns()                 # jamais laisser la base amputée
        with main.engine.begin() as c:
            c.execute(text("DELETE FROM user_scenarios WHERE id = :s"), {"s": sid})


@pytest.mark.parametrize("row", ROWS, ids=[str(r[0]) for r in ROWS])
def test_the_python_predicate_of_the_concepts_agrees_with_its_sql(row):
    """Le seul des trois qui ait un jumeau Python : les deux doivent dire la même chose,
    sans quoi la passe et le panneau divergent, ce qui est l'origine de ce test."""
    _id, abstract, attempts, _ft, pico, readable = row
    verdict = _concepts_annotatable({"abstract": abstract, "concepts_attempts": attempts,
                                     "pico_json": {"p": "x"} if pico else None})
    assert verdict is ("concepts" in readable), f"ligne {_id}"


def _engine_ok() -> bool:
    try:
        with main.engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture()
def corpus(db_conn):
    if not _engine_ok():
        pytest.skip("main.engine cannot reach the database")
    from conftest import ensure_document_columns
    with db_conn.cursor() as cur:
        cur.execute("SELECT to_regclass('user_scenarios') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_user_scenarios_table()
        cur.execute("SELECT to_regclass('scenario_settings') IS NULL")
        if cur.fetchone()[0]:
            main._ensure_scenario_settings_table()
        cur.execute("CREATE TABLE IF NOT EXISTS literature_document (id BIGINT PRIMARY KEY)")
        cur.execute("CREATE TABLE IF NOT EXISTS article_scenarios ("
                    "scenario_id TEXT, document_id BIGINT, PRIMARY KEY (scenario_id, document_id))")
        created_chunk_table = ensure_document_columns(cur)
        # Autosuffisant : un autre fichier du lot recrée `literature_document` avec ses
        # propres colonnes (tests/test_the_maps_draw_the_relevant_set.py la DROP), et le
        # panneau lit TOUTES les lignes du contrat, pas seulement les trois d'ici. Une
        # colonne manquante faisait échouer sa requête entière, et ses lignes revenaient
        # sans `of` : la liste ci-dessous est donc celle que le PANNEAU lit, pas celle que
        # ce test écrit.
        for col, typ in (("title", "TEXT"), ("abstract", "TEXT"), ("source", "TEXT"),
                         ("is_duplicate", "BOOLEAN DEFAULT FALSE"), ("pico_json", "JSONB"),
                         ("extraction_json", "JSONB"), ("concepts_json", "JSONB"),
                         ("epi_params_json", "JSONB"), ("epi_params_at", "TIMESTAMP"),
                         ("country", "TEXT"),
                         ("pico_attempts", "INTEGER DEFAULT 0"),
                         ("extraction_attempts", "INTEGER DEFAULT 0"),
                         ("concepts_attempts", "INTEGER DEFAULT 0"),
                         ("has_fulltext", "BOOLEAN DEFAULT FALSE"),
                         ("project_context", "TEXT DEFAULT 'literev'")):
            cur.execute(f"ALTER TABLE literature_document ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("similarity_score", "DOUBLE PRECISION"),
                         ("rerank_score", "DOUBLE PRECISION"),
                         ("screening_status", "TEXT"),
                         ("assigned_at", "TIMESTAMP"), ("screened_at", "TIMESTAMP")):
            cur.execute(f"ALTER TABLE article_scenarios ADD COLUMN IF NOT EXISTS {col} {typ}")
        ids = [r[0] for r in ROWS]
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        cur.execute("INSERT INTO user_scenarios (id, name, query, mode, filters, kind) "
                    "VALUES (%s, 'Nothing to read', 'dengue', 'boolean', '{}', 'review')",
                    (SID,))
        for _id, abstract, attempts, has_ft, pico, _r in ROWS:
            cur.execute(
                "INSERT INTO literature_document (id, title, source, abstract, pico_json,"
                " pico_attempts, extraction_attempts, concepts_attempts, project_context)"
                " VALUES (%s, %s, 'pubmed', %s, %s, %s, %s, %s, 'literev')",
                (_id, f"T{_id}", abstract, '{"p": "x"}' if pico else None,
                 attempts, attempts, attempts))
            # Tous pertinents par leur score, sauf qu'une notice sans résumé exploitable ne
            # l'est que par une inclusion à la main : c'est la porte, et elle ne bouge pas.
            no_abstract = not abstract or len(abstract) < ABSTRACT_MIN_CHARS
            cur.execute("INSERT INTO article_scenarios (scenario_id, document_id,"
                        " similarity_score, screening_status) VALUES (%s, %s, 0.9, %s)",
                        (SID, _id, "included" if no_abstract else None))
            if has_ft:
                cur.execute("INSERT INTO document_chunk (document_id, content, chunk_type)"
                            " VALUES (%s, 'the whole paper', 'fulltext_section')", (_id,))
    yield db_conn
    with db_conn.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM document_chunk WHERE document_id = ANY(%s)", ([r[0] for r in ROWS],))
        cur.execute("DELETE FROM literature_document WHERE id = ANY(%s)", ([r[0] for r in ROWS],))
        cur.execute("DELETE FROM scenario_settings WHERE scenario_id = %s", (SID,))
        cur.execute("DELETE FROM user_scenarios WHERE id = %s", (SID,))
        if created_chunk_table:
            cur.execute("DROP TABLE document_chunk")


def _panel(key: str) -> dict:
    from fastapi.testclient import TestClient
    body = TestClient(main.app).get(f"/user-scenarios/{SID}/outputs").json()
    rows = body.get("outputs") or body.get("rows") or []
    return next((o for o in rows if o.get("key") == key), {})


@pytest.mark.parametrize("key", ("pico", "extraction", "concepts"))
def test_the_panel_counts_as_done_what_no_pass_will_ever_produce(corpus, key):
    """`n_done` = les articles qui portent l'artefact PLUS ceux qu'aucune passe ne peut
    lire. Aucune de ces lignes ne porte d'extraction ni de concepts, donc `n_done` y vaut
    exactement le nombre d'illisibles ; trois portent un PICO, et ces trois s'ajoutent sur
    cette ligne-là. `n`, lui, reste le FAIT : le panneau ne l'arrondit pas."""
    row = _panel(key)
    unreadable = sum(1 for r in ROWS if key not in r[5])
    held = sum(1 for r in ROWS if key == "pico" and r[4])     # pico_json déjà écrit
    assert row.get("of") == len(ROWS), "les sept articles sont pertinents"
    assert row.get("n") == held, "le compte du fait n'invente rien"
    # Un article peut à la fois porter l'artefact et être illisible (7605 : un PICO, et
    # trois essais épuisés) : `done` est une union, pas une somme.
    done = sum(1 for r in ROWS if key not in r[5] or (key == "pico" and r[4]))
    assert row.get("n_done") == done, (
        f"{key} : {row.get('n_done')} comptés faits pour {done} attendus "
        f"({unreadable} illisibles, {held} déjà faits)")


def test_a_review_whose_gaps_cannot_close_is_ready_not_partial(corpus):
    """Le cas qui fait exister ce test : un scénario dont tous les articles restants sont
    illisibles ne doit pas rester « partiel » pour toujours, avec un bouton payant en face.
    On ne garde que les lignes illisibles pour les trois passes."""
    kept = [r for r in ROWS if not r[5]]
    with corpus.cursor() as cur:
        cur.execute("DELETE FROM article_scenarios WHERE scenario_id = %s"
                    " AND document_id <> ALL(%s)", (SID, [r[0] for r in kept]))
    for key in ("pico", "extraction", "concepts"):
        row = _panel(key)
        assert row.get("of") == len(kept)
        assert row.get("state") == main.READY, (
            f"{key} : {row.get('state')} alors que rien ne peut plus être lu")
        # Le bouton reste offert sur une ligne faite, comme pour toute couverture complète
        # (on peut vouloir refaire une passe après un changement de version) : ce qui
        # change, et ce qui compte, est que l'écran n'annonce plus un manque à combler.
        assert row.get("n_done") == len(kept)
        # `n` ne bouge pas pour autant : un de ces trois articles porte un PICO (ses
        # trois essais épuisés sur un long résumé), et la ligne le dit toujours.
        assert row.get("n") == sum(1 for r in kept if key == "pico" and r[4])
