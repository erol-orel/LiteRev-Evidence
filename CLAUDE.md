# House rules for this repository

## No em dashes, anywhere, ever

Never write the em dash character (U+2014) in this repository or about it: not in code,
comments, interface strings, LLM prompts, documentation, scripts, workflows, commit
messages, pull request titles or descriptions, nor in chat replies about this project.
Use a comma, a colon, a plain hyphen or a middle dot instead. LLM prompts that generate
text must keep asking the model not to use it.

`tests/test_no_em_dashes.py` scans every tracked text file and fails CI on the first one.

## Every extraction reads all the relevant papers

Any information or evidence extraction (brief, recommended actions, variables and model
spec, epidemiological parameters, concepts, the study card, any future one) draws on **all** the relevant
articles of the scenario: those above the similarity threshold, plus those a reviewer
included by hand, and never the excluded. Never a sample, never a top 20, 25, 30 or 40.

A corpus of several thousand abstracts does not fit in one prompt, so the rule is kept by
map then reduce, and any new extraction must follow the same shape:

- **map**: extract the per-article facts once and cache them on the article row
  (`pico_json`, `concepts_json`), so the cost is one-time and incremental;
- **reduce**: `api/digest.py` aggregates those facts over the entire relevant subset in
  SQL, with no LLM and no sampling. The generator writes over that digest and reproduces
  only a handful of articles, for quotation, with an explicit instruction that its
  conclusions must hold for the whole corpus.

Article caps default to zero, meaning no limit. A positive `EPI_PARAM_MAX_ARTICLES`,
`CONCEPT_MAX_ARTICLES` or `CONCEPT_GRAPH_MAX_ARTICLES` is an operational fallback for a
day when the LLM budget must be held, not a normal setting. The clustering and the
similarity graph keep their caps: they are projections bounded by memory, not extractions,
and the interface says how many articles they draw.

`tests/test_full_corpus_digest.py` pins both halves.

## Working conventions

- Backend: the `api/` package, one module per domain; `main.py` is the entry point and
  re-exports every name. Tests patch names with `patch_app` (`tests/conftest.py`).
- The integration tests run on a throwaway database they create next to `DB_URL` and drop
  at the end (`tests/throwaway_db.py`), never on its own tables; still, point `DB_URL` only at
  a server whose data does not matter.
- Every merge to `main` deploys to production and restarts the API, which cuts the
  searches and pipelines in flight. A pipeline the restart cut resumes on its own a minute
  after the start, from the first step its pass left unfinished, taking over what that pass
  finished instead of paying for it again; a pipeline the AI provider cut (credit, quota, key,
  outage) waits and resumes the same way once a chat call is answered again. A search alone is
  relaunched at startup only for a new scenario (never through a full pipeline, created less
  than 48 hours ago); an existing scenario's is left interrupted, to relaunch from its card. An
  extraction a reviewer or a pipeline asked for keeps its request on its scenario and resumes
  on its own after a restart or the daily budget pause, until every relevant article is read or
  given up with its reason. Do not merge during a presentation.
- Python versions are frozen in `constraints.txt` (from the server's venv): every `pip install`,
  CI's and `deploy.sh`'s, passes `-c constraints.txt`. A new or moved package needs its pin
  there; `requirements-dev.txt` is production plus the test tools.
- Frontend strings live in `frontend/src/i18n/locales/{fr,en}.ts`; both files must carry
  the same keys and the same `{placeholders}`.
- The interface has two themes, and **no colour is written in stone**. Tailwind's hues are
  CSS variables, so a class like `text-rose-300` flips on its own: the light theme gives
  each shade the opposite shade of the same hue. `white` means the foreground, not the
  colour white, so `text-white/70` reads dark on a light page; the white that must stay
  white, on a solid button, is `text-onsolid`. A new hue goes in `HUES`
  (`frontend/tailwind.config.js`) and in `frontend/scripts/gen-theme.mjs`, then
  `node scripts/gen-theme.mjs` regenerates `src/theme.css`. Never write `bg-[#0a1410]`:
  use a theme variable, as in `bg-[rgb(var(--surface))]`. An SVG attribute cannot read a
  CSS variable, so a chart takes its colours from `chartColors(useResolvedTheme())`.
  A coloured TEXT (`text-amber-400`) reads its own variable (`--t-…`), which the generator
  steps along the same hue until it reads at 4.5:1 on every background; its fill and its line
  keep the plain shade. From `/50` up, a coloured text is drawn opaque, and `text-white/<n>`
  adds the theme's `--text-lift`, so that it too reads at 4.5:1 on a white card. In the light theme a panel (`bg-white/5`, `bg-white/[0.03]`, or a tinted
  `bg-gold-500/5`) is a white card on a sage canvas, and a panel in a panel a faint well
  (`src/index.css`, `tintedCards`); lines (`border-white/*`) are multiplied by `--line-gain`.
  An opacity modifier off Tailwind's scale of fives (`/3`, `/8`) generates nothing unless
  `opacity` in `tailwind.config.js` names it.
  `tests/test_the_interface_has_two_themes.py` and `tests/test_secondary_ink_reads_in_both_themes.py`
  pin all of this.

## Where the keys live (names only, never a value)

- The API reads `/etc/literev-api.env`, the canonical file. On the server,
  `scripts/env_audit.py --live` says which file each setting comes from, by fingerprint
  only; `GET /sources/health` says whether each source key is loaded (`config`).
- `SEMANTIC_SCHOLAR_API_KEY`, `COHERE_API_KEY` and `OPENALEX_API_KEY` are kept in the
  GitHub **environment "production"**, not as repository secrets. The deploy job writes
  them into the canonical file on every deploy, reading the first of their usual names that
  is set (secret or variable: `S2_API_KEY`, `COHERE_KEY`, `OPENALEX_KEY`...), and its log
  names the one that held each key, or says none did, never a value: read it there when a
  key seems missing. The manual server command runs in "production-admin" and sees them
  empty.
- `OPENAI_API_KEY` (the embeddings, whatever answers the chat roles) is a line of the
  canonical file written by hand. A key set in the environment "production" as the secret
  `LITEREV_OPENAI_API_KEY` replaces it at the next deploy; a name of its own, so a forgotten
  repository secret `OPENAI_API_KEY` can never replace the key in service.
- OpenAlex takes its key in the URL (`api_key=`): every OpenAlex call goes through
  `openalex_params` (`api/sources.py`), and any error text that can carry a URL goes through
  `redact_keys` (`api/core.py`) before it is logged or stored. Without the key, OpenAlex
  draws on a small daily budget shared by the server's IP address and answers 429
  "Insufficient budget" once it is spent, until midnight UTC.
- `CORE_API_KEY` (CORE, the search source and the full-text step) is written into the canonical
  file by the deploy job from the GitHub environment "production" (secret `CORE_API_KEY` or
  `CORE_KEY`), and was copied there once from `/opt/literev-api/secrets.env`, where it lived
  alone. CORE is watched: `GET /sources/health` and the owner's monitor say its state in its own
  words, and `SOURCES_WATCH_EMAIL` (a variable of that environment) is emailed when it has been
  down for hours, and when an AI provider (OpenAI, Claude) refuses its calls for want of credit. Runbook, "CORE, once and for all".
- `SMTP_PASS`, the password of the mailbox LiteRev sends from (digests, forecast levels, CORE's
  outages, a provider out of credit), is a secret of the GitHub environment "production" (or `SMTP_PASSWORD`), written by
  the deploy job the same way; change it there, never over SSH or in a chat. The other mail
  settings (`SMTP_HOST`, `SMTP_USER`, `SMTP_PORT`, `SMTP_SECURITY`) were copied once from
  `/opt/literev-api/secrets.env` to the canonical file.
- `ADMIN_API_KEY` (the owner's live monitor and limits, opened in the app with `#admin`) is
  a secret of the GitHub environment "production", written by the deploy job the same way;
  unset or shorter than 32 characters, `/admin/monitor` and `/admin/limits` answer 404. A limit changed
  in its panel (`runtime_settings.py`) wins over `/etc/literev-api.env` until it is reset
  there, and `scripts/env_audit.py --live` does not see it.
- `ANTHROPIC_API_KEY` (Claude, when the panel's `LLM_PROVIDER` hands it the chat calls;
  embeddings stay on OpenAI) is a secret of the GitHub environment "production" too (or
  `CLAUDE_API_KEY`), never a variable, written by the deploy job the same way. Without it the
  panel refuses the switch. `redact_keys` masks its value and any `Bearer` credential.
- `LOCAL_LLM_API_KEY` (the university's open-model server, Hactar, when the panel's
  `LLM_LOCAL_ROLES` hands it chat roles) is a secret of the GitHub environment "production",
  written by the deploy job the same way; its address `LOCAL_LLM_BASE_URL` and its model
  `LOCAL_LLM_MODEL` may be secrets or variables there. `redact_keys` masks the key. Runbook 10c.
- Every route but `/health` needs a key (api/core.py, `access_refusal`): `WRITE_API_KEY` is the
  master key (everything), and each user has its own key, issued from `#admin` and stored as
  its SHA-256 only (`api_users`), which sees the shared library and its own scenarios
  (`user_scenarios.owner_user_id`). Runbook section 22.
- Never print, commit or paste a key: check presence, never values. More in
  `docs/ops-runbook.md`, "Keys".
