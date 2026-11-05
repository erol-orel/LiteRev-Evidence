-- ============================================================
-- LiteRev-Evidence - Schéma PostgreSQL
-- Tenu à la main (le générateur d'origine, scripts/generate_schema.py, écrasait les ajouts
-- manuels et a été supprimé) : type vector, séquences, trigger function, index GIN
-- ============================================================

-- Extensions requises
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ──────────────────────────────────────────────────────────
-- Séquences
-- ──────────────────────────────────────────────────────────
CREATE SEQUENCE IF NOT EXISTS literature_document_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;

CREATE SEQUENCE IF NOT EXISTS document_chunk_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;

-- ──────────────────────────────────────────────────────────
-- Table: alembic_version
-- ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS alembic_version (
    version_num VARCHAR(32) NOT NULL,
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- ──────────────────────────────────────────────────────────
-- Table: literature_document
-- ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS literature_document (
    id              BIGINT      NOT NULL DEFAULT nextval('literature_document_id_seq'::regclass),
    external_id     TEXT,
    source          TEXT        NOT NULL,
    title           TEXT        NOT NULL,
    abstract        TEXT,
    year            INTEGER,
    url             TEXT,
    created_at      TIMESTAMP   DEFAULT now(),
    updated_at      TIMESTAMP   DEFAULT now(),
    project_context VARCHAR(32) DEFAULT 'eva'::character varying,
    source_type     VARCHAR(64),
    disease_or_condition  VARCHAR(128),
    scenario_type         VARCHAR(128),
    geographic_scope      VARCHAR(128),
    evidence_category     VARCHAR(64),
    CONSTRAINT literature_document_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_literature_document_external_id
    ON literature_document (external_id);
CREATE INDEX IF NOT EXISTS ix_literature_document_project_context
    ON literature_document (project_context);
CREATE INDEX IF NOT EXISTS ix_literature_document_scenario_type
    ON literature_document (scenario_type);
CREATE INDEX IF NOT EXISTS ix_literature_document_year
    ON literature_document (year);

-- ──────────────────────────────────────────────────────────
-- Table: document_chunk
-- ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS document_chunk (
    id            BIGINT             NOT NULL DEFAULT nextval('document_chunk_id_seq'::regclass),
    document_id   BIGINT             NOT NULL,
    chunk_index   INTEGER            NOT NULL,
    content       TEXT               NOT NULL,
    embedding     vector(1536),                          -- pgvector : dimension OpenAI text-embedding-3-small
    created_at    TIMESTAMP          DEFAULT now(),
    search_vector TSVECTOR,
    chunk_type    TEXT,
    section_label TEXT,
    char_start    INTEGER,
    char_end      INTEGER,
    token_count   INTEGER,
    chunk_weight  DOUBLE PRECISION   DEFAULT 1.0,
    metadata_json JSONB              DEFAULT '{}'::jsonb,
    CONSTRAINT document_chunk_pkey PRIMARY KEY (id),
    CONSTRAINT document_chunk_document_id_fkey
        FOREIGN KEY (document_id) REFERENCES literature_document (id) ON DELETE CASCADE
);

-- Index B-tree standard
CREATE INDEX IF NOT EXISTS document_chunk_doc_idx
    ON document_chunk (document_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_document_chunk_chunk_type
    ON document_chunk (chunk_type);
CREATE INDEX IF NOT EXISTS idx_document_chunk_chunk_weight
    ON document_chunk (chunk_weight);

-- Index GIN pour recherche full-text et JSONB
CREATE INDEX IF NOT EXISTS ix_document_chunk_search_vector
    ON document_chunk USING GIN (search_vector);
CREATE INDEX IF NOT EXISTS idx_document_chunk_metadata_json
    ON document_chunk USING GIN (metadata_json);

-- Index IVFFlat pour recherche vectorielle (pgvector)
-- Note : à créer APRÈS l'ingestion initiale du corpus (>= 1000 lignes)
-- CREATE INDEX IF NOT EXISTS document_chunk_embedding_ivfflat
--     ON document_chunk USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);

-- ──────────────────────────────────────────────────────────
-- Fonction trigger : mise à jour automatique du search_vector
-- ──────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION document_chunk_search_vector_update()
RETURNS TRIGGER AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('english', coalesce(NEW.section_label, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(NEW.content, '')), 'B');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ──────────────────────────────────────────────────────────
-- Triggers
-- ──────────────────────────────────────────────────────────
DROP TRIGGER IF EXISTS trg_document_chunk_search_vector ON document_chunk;
CREATE TRIGGER trg_document_chunk_search_vector
    BEFORE INSERT OR UPDATE ON document_chunk
    FOR EACH ROW EXECUTE FUNCTION document_chunk_search_vector_update();

-- ──────────────────────────────────────────────────────────
-- Table: article_scenarios  (lien N-N document ↔ scénario)
-- ──────────────────────────────────────────────────────────
-- Cette table était ABSENTE de ce fichier alors que main.py l'interroge partout
-- (≈100 références). Elle n'existait qu'en production, posée historiquement par un
-- script ad hoc : les migrations Alembic se contentent de lui AJOUTER des colonnes et
-- se sautent elles-mêmes quand elle manque, et le DDL de démarrage l'ALTER directement.
-- Sur une base neuve, cet ALTER échouait et faisait ANNULER (rollback transactionnel)
-- la création de user_scenarios faite juste avant dans le même bloc - d'où une base
-- inutilisable où /health répondait pourtant 200.
-- Garde-fou : tests/test_fresh_db_bootstrap.py.
CREATE TABLE IF NOT EXISTS article_scenarios (
    scenario_id        TEXT   NOT NULL,
    document_id        BIGINT NOT NULL,
    similarity_score   DOUBLE PRECISION,
    rerank_score       FLOAT,                  -- rerank cross-encoder (ordre d'affichage)
    cluster_id         INTEGER,
    cluster_label      TEXT,
    -- Screening par scénario (migration c8d4e2f1a9b3)
    screening_status   TEXT,
    screening_reason   TEXT,
    screening_notes    TEXT,
    screened_at        TIMESTAMP,
    -- Double lecture aveugle par scénario (migration e2f6a8b3c5d7)
    reviewer_1_status  VARCHAR(20),
    reviewer_1_reason  TEXT,
    reviewer_2_status  VARCHAR(20),
    reviewer_2_reason  TEXT,
    kappa_resolved     BOOLEAN DEFAULT FALSE,
    kappa_final_status VARCHAR(20),
    assigned_at        TIMESTAMP DEFAULT now(),  -- date du lien (nouveauté des alertes)
    CONSTRAINT article_scenarios_pkey PRIMARY KEY (scenario_id, document_id)
);

-- Pas de clé étrangère vers literature_document : la production n'en a pas (les
-- fixtures d'intégration le notent explicitement), et en ajouter une ici ferait
-- diverger une base neuve de la base existante.
CREATE INDEX IF NOT EXISTS ix_article_scenarios_document
    ON article_scenarios (document_id);
CREATE INDEX IF NOT EXISTS ix_article_scenarios_scen_screen
    ON article_scenarios (scenario_id, screening_status);
CREATE INDEX IF NOT EXISTS ix_article_scenarios_scen_kappa
    ON article_scenarios (scenario_id, kappa_final_status);

-- ─────────────────────────────────────────────────────────────────────────────
-- Comptabilité des appels OpenAI (migration a7c2e9b5d413 - cf. llm_usage.py)
-- L'application appelait l'API depuis une trentaine d'endroits sans jamais lire
-- `response.usage` : la seule trace d'une dépense était la facture. Une ligne par
-- appel, étiquetée de la fonction appelante, rend la question « qui dépense »
-- répondable en une requête (/llm-usage).
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS llm_usage (
    id                BIGSERIAL PRIMARY KEY,
    ts                TIMESTAMPTZ NOT NULL DEFAULT now(),
    purpose           TEXT        NOT NULL,
    model             TEXT        NOT NULL,
    prompt_tokens     INTEGER     NOT NULL DEFAULT 0,
    completion_tokens INTEGER     NOT NULL DEFAULT 0,
    total_tokens      INTEGER     NOT NULL DEFAULT 0,
    -- Parties de prompt_tokens lues dans le cache de prompt de Claude et écrites dedans
    -- (migration d4b8e2f6a1c3) : facturées à leurs propres tarifs, 0 pour tout appel OpenAI.
    cache_read_tokens  INTEGER    NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER    NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_ts ON llm_usage (ts DESC);
CREATE INDEX IF NOT EXISTS idx_llm_usage_purpose_ts ON llm_usage (purpose, ts DESC);

-- ─────────────────────────────────────────────────────────────────────────────
-- Recherche plein texte (migration b8d3f0a6c1e7 - cf. lexical_search.py, source de
-- vérité de ce DDL, appliqué aussi au démarrage de l'application)
-- Un tsvector par document (titre + résumé + chunks de texte intégral), indexé GIN :
-- la requête booléenne ENTIÈRE devient un seul tsquery évalué dans l'index, avec une
-- sémantique PAR DOCUMENT. Remplace les LIKE '%terme%' (55 à 240 s par requête sur le
-- corpus de production). Tenu à jour par triggers. Le worker de l'application remplit
-- les documents existants et recalcule les lignes marquées `stale`.
-- NB : pas de point-virgule dans ces commentaires - tests/test_fresh_db_bootstrap.py
-- découpe ce fichier sur les points-virgules hors corps $$…$$, commentaires compris.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS document_search (
    document_id BIGINT PRIMARY KEY
                REFERENCES literature_document (id) ON DELETE CASCADE,
    tsv         TSVECTOR,
    stale       BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tsv_version SMALLINT DEFAULT 2
);
ALTER TABLE document_search ADD COLUMN IF NOT EXISTS tsv_version SMALLINT;
ALTER TABLE document_search ALTER COLUMN tsv_version SET DEFAULT 2;
CREATE INDEX IF NOT EXISTS ix_document_search_tsv ON document_search USING gin (tsv);
CREATE INDEX IF NOT EXISTS ix_document_search_stale ON document_search (document_id) WHERE stale;
CREATE INDEX IF NOT EXISTS ix_document_search_outdated_v2 ON document_search (document_id) WHERE tsv_version IS DISTINCT FROM 2;

-- La ponctuation qui sépare deux mots (lexical_search.SEPARATOR_PATTERN), du côté du
-- texte comme du côté des termes : A(H5N1), A/H5N1 et 2.3.4.4b s'y découpent pareil.
CREATE OR REPLACE FUNCTION literev_separate(p_text TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT btrim(regexp_replace(coalesce(p_text, ''), '[\]\[!"#$%&''()+,./:;<=>?@\\^`{|}~\s]+', ' ', 'g'))
$$;

CREATE OR REPLACE FUNCTION literev_document_tsv(p_id BIGINT) RETURNS TSVECTOR
LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    v_head TSVECTOR;
    v_body TSVECTOR;
BEGIN
    SELECT to_tsvector('english', literev_separate(coalesce(title, '') || ' ' || coalesce(abstract, '')))
      INTO v_head
      FROM literature_document
     WHERE id = p_id;
    IF v_head IS NULL THEN
        RETURN NULL;
    END IF;
    BEGIN
        SELECT to_tsvector('english', literev_separate(string_agg(content, ' ' ORDER BY chunk_index, id)))
          INTO v_body
          FROM document_chunk
         WHERE document_id = p_id
           AND chunk_type IS DISTINCT FROM 'title_abstract'
           AND chunk_type IS DISTINCT FROM 'fulltext_refused';
    EXCEPTION WHEN program_limit_exceeded THEN
        v_body := NULL;
    END;
    RETURN v_head || coalesce(v_body, ''::tsvector);
END
$$;

CREATE OR REPLACE FUNCTION literev_document_search_doc_trg() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO document_search (document_id, tsv, stale, updated_at, tsv_version)
    VALUES (NEW.id, literev_document_tsv(NEW.id), FALSE, now(), 2)
    ON CONFLICT (document_id) DO UPDATE
        SET tsv = EXCLUDED.tsv, stale = FALSE, updated_at = now(),
            tsv_version = EXCLUDED.tsv_version;
    RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION literev_document_search_chunk_trg() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
DECLARE
    v_doc  BIGINT;
    v_type TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_doc := OLD.document_id; v_type := OLD.chunk_type;
    ELSE
        v_doc := NEW.document_id; v_type := NEW.chunk_type;
    END IF;
    IF v_type IS DISTINCT FROM 'title_abstract' THEN
        IF TG_OP = 'DELETE' THEN
            UPDATE document_search SET stale = TRUE WHERE document_id = v_doc;
        ELSE
            INSERT INTO document_search (document_id, tsv, stale)
            SELECT v_doc, NULL, TRUE
             WHERE EXISTS (SELECT 1 FROM literature_document WHERE id = v_doc)
            ON CONFLICT (document_id) DO UPDATE SET stale = TRUE;
        END IF;
    END IF;
    RETURN NULL;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                   WHERE t.tgname = 'trg_document_search_doc_ins' AND c.relname = 'literature_document') THEN
        CREATE TRIGGER trg_document_search_doc_ins
            AFTER INSERT ON literature_document
            FOR EACH ROW EXECUTE PROCEDURE literev_document_search_doc_trg();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                   WHERE t.tgname = 'trg_document_search_doc_upd' AND c.relname = 'literature_document') THEN
        CREATE TRIGGER trg_document_search_doc_upd
            AFTER UPDATE OF title, abstract ON literature_document
            FOR EACH ROW
            WHEN (OLD.title IS DISTINCT FROM NEW.title OR OLD.abstract IS DISTINCT FROM NEW.abstract)
            EXECUTE PROCEDURE literev_document_search_doc_trg();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                   WHERE t.tgname = 'trg_document_search_chunk_ins' AND c.relname = 'document_chunk') THEN
        CREATE TRIGGER trg_document_search_chunk_ins
            AFTER INSERT ON document_chunk
            FOR EACH ROW EXECUTE PROCEDURE literev_document_search_chunk_trg();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                   WHERE t.tgname = 'trg_document_search_chunk_del' AND c.relname = 'document_chunk') THEN
        CREATE TRIGGER trg_document_search_chunk_del
            AFTER DELETE ON document_chunk
            FOR EACH ROW EXECUTE PROCEDURE literev_document_search_chunk_trg();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                   WHERE t.tgname = 'trg_document_search_chunk_upd' AND c.relname = 'document_chunk') THEN
        CREATE TRIGGER trg_document_search_chunk_upd
            AFTER UPDATE OF content ON document_chunk
            FOR EACH ROW EXECUTE PROCEDURE literev_document_search_chunk_trg();
    END IF;
END
$$;
