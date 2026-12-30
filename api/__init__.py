"""LiteRev API, one module per domain. Import order matters: the startup DDL of each
module runs when it is imported, in the order MODULES lists them, and modules only
import from the ones before them at module level (later ones are imported lazily inside
functions). `main` at the repository root is the composition root and entry point.
"""
MODULES = (
    "core",
    # The Unicode font of every PDF (DejaVu Sans), registered once. Pure but for reportlab.
    "pdf_fonts",
    # A record's language as ISO 639-1, from its source or its title and abstract. Pure: read
    # by the ingestion (sources), the corpus filters and the bulk exclusion.
    "languages",
    "study_design",
    # The eligibility criteria of a review (period, languages, designs) and the PubMed count of
    # its strategy before it exists: the creation wizard (lot B). Reads languages and
    # study_design; search, sources and pipeline lazily.
    "eligibility",
    "pico_map",
    # The terms of measure of an epidemiological parameter, and the flag kept per article
    # (WP-18): read by schema_boot (its DDL), relevance (the threshold curve) and variables.
    "param_terms",
    "documents",
    "scenario_store",
    "schema_boot",
    "system",
    "search",
    "sources",
    "corpus",
    # Un texte rapporté est-il l'article ? Pur, plus le nettoyage des pages d'accueil rangées
    # comme textes intégraux (Cost PR C) ; lu par le pipeline et par additions à l'appel.
    "fulltext_check",
    "enrichment",
    # The study card of every relevant article (countries, region, years, sample size): the
    # catch-up pass for a PICO written before the card, its request and its routes. The
    # reduce is api/digest.py.
    "study_card",
    "terrain",
    "living_review",
    "clustering",
    "knowledge_graph",
    # The concepts of every article as a table, kept by triggers and read again by the
    # worker; the concept filter of the Corpus tab and its counts read it in SQL.
    "concept_table",
    # The evidence gap map, the one gap rule (read by digest and alerts), and the concepts
    # around one concept by lift: SQL over the concept table.
    "concept_gaps",
    # The retractions, concerns and corrections published against an article, copied from
    # Crossref: read by every list of articles and by the exports.
    "notices",
    # The searches a review ran (what each database received), the duplicates removed, the files
    # imported: the PRISMA-S report. Written by pipeline, search and additions, lazily.
    "search_history",
    "double_blind",
    # The full-text stage of the double blind (its votes, conflicts, kappa and PRISMA figures).
    "fulltext_stage",
    # The journal of the screening (every decision, vote, threshold and seat, by triggers) and
    # the briefs replaced: after the tables it watches.
    "decision_log",
    "alerts",
    "scenarios",
    "members",
    "pipeline",
    "relevance",
    "digest",
    "exports",
    # Each reviewer's screening decisions, for a public deposit: reads the double blind's
    # votes and kappa and the exports' snapshot and workbook helpers.
    "screening_export",
    "review",
    # The nearest neighbours of each article: near-duplicates, possibly missed papers,
    # outliers, the neighbours of one article. Reads double_blind's writer and exports' IDs.
    "neighbours",
    "learning",
    "additions",
    # The full text a reviewer supplies for one record: reads additions' PDF reader.
    "fulltext_supply",
    "review_import",
    # The frozen versions of a living review (date, who, PRISMA answer, ids, brief, threshold):
    # reads review and evidence lazily.
    "review_versions",
    # The PRISMA diagram of an updated review: a frozen version against the review of now.
    "prisma_update",
    # The corpus filters on a record's properties and the bulk exclusion by a rule, undoable.
    "bulk_screening",
    "screening_stop",
    "subsets",
    "evidence",
    "report",
    "assistant",
    "questions",
    "variables",
    "model_spec",
    "actions",
    "model_data",
    "seir",
    "situation_reports",
    "model_training",
    # The jobs the API runs once a day by itself (the living review, the alert digests, the
    # monitor of each model), each run locked and recorded; it reads the three lazily.
    "scheduled_jobs",
    # The forecast workspace: a place, its services, its feeds kept as versions, a run a day
    # kept as it was made, and the scores on past seasons; reads scheduled_jobs at import.
    "forecasts",
    # Who shares a forecast (viewers, deciders, invitations) and who hears of its alert levels
    # by email; reads forecasts, members and alerts at import.
    "forecast_sharing",
    "diseases",
    "codebook",
    "extraction_review",
    "geography",
    "extraction",
    "pooling",
    "extraction_report",
    # The risk-of-bias tools (RoB 2, ROBINS-I, ROBINS-E, Newcastle-Ottawa, JBI), pure: their
    # domains, their questions and their own algorithms.
    "rob_tools",
    # The appraisal of every included study with ONE of those tools: the model's proposal with
    # a quote per answer, and the reviewer's judgement, which is the one that counts. Reads
    # pico_map (the text and the call), study_design (the design) and pooling (the settings).
    "risk_of_bias",
    # What the papers report, item by item, as files: reads extraction and extraction_report.
    "extraction_items",
    # A review's own Excel extraction template, filled per paper with quotes, and the
    # reviewers' workbook given back filled; reads extraction's text and checks at import.
    "extraction_templates",
    # What that template says, column by column, for the analysis step: reads its answers.
    "grid_summary",
    # Le registre des variables d'intérêt lit tous les précédents (codebook, extraction,
    # géographie, devis, clusters, pooling) : il vient donc en dernier, et peut les
    # importer au niveau du module.
    "variables_of_interest",
    # La lecture d'une annexe de codebook : elle lit additions (PDF, xlsx) et codebook.
    "codebook_reader",
    # Le contrat de complétude : ce qu'un scénario devrait contenir, et ce qu'il contient.
    # Il ne lit que core, digest et scenario_store, mais il DÉCRIT tous les autres : en
    # dernier, pour que la liste puisse nommer n'importe quelle étape du pipeline.
    "outputs",
    "costs",
    # Le moniteur d'administration : il lit les registres de tâches de tous les autres.
    "admin",
)
