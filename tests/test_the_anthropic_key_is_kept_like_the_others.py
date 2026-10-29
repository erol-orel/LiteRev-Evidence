"""The Anthropic key is kept like the other keys: written by the deploy from the GitHub
environment "production" (a secret only, its name logged, never its value), listed empty in
.env.example, and masked everywhere the OpenAI key is (redact_keys, the log filter, Sentry),
with the `Bearer` header the Anthropic SDK sends it in."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import quote, quote_plus

import pytest

pytest.importorskip("fastapi")

from api import core  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SECRET = "sk-ant-api03-" + "Zx9/Q+w" * 6 + "AA"


def test_redact_keys_masks_the_anthropic_key_raw_and_url_encoded(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    for form in (SECRET, quote(SECRET, safe=""), quote_plus(SECRET)):
        out = core.redact_keys(f"Claude (claude-opus-5-5): key: refused {form} [request req_1]")
        assert SECRET not in out and form not in out, form
    assert "ANTHROPIC_API_KEY" in core._OTHER_KEY_SETTINGS


def test_a_bearer_credential_is_masked_even_when_it_is_not_the_configured_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = core.redact_keys("headers: {'Authorization': 'Bearer abcdefgh12345678.xyz', 'x': 1}")
    assert "abcdefgh12345678" not in out and "Bearer <redacted>" in out
    assert "sk-ant-" not in core.redact_keys("a stray sk-ant-api03-ABCDEFGHIJKLMNOP in a line")
    assert core.redact_keys("a Bearer token in prose") == "a Bearer token in prose"


def test_the_log_filter_and_sentry_mask_it(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    record = logging.LogRecord("literev-api", logging.WARNING, __file__, 1, "refused %s", (SECRET,), None)
    core._RedactKeysFilter().filter(record)
    assert SECRET not in record.getMessage()
    event = {"request": {"headers": {"Authorization": f"Bearer {SECRET}", "anthropic-api-key": SECRET}},
             "extra": {"line": f"key={SECRET}"}}
    scrubbed = core._scrub_sentry_event(event)
    assert SECRET not in repr(scrubbed)
    assert scrubbed["request"]["headers"]["anthropic-api-key"] == core._SENTRY_FILTERED


def test_the_deploy_writes_the_anthropic_key_from_secrets_only_and_prints_its_name_only():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Install the API keys kept in this environment"):
                text.index("- name: Deploy via SSH")]
    assert re.search(r"N1_ANTHROPIC_API_KEY: \$\{\{ secrets\.ANTHROPIC_API_KEY \}\}", step)
    assert re.search(r"N2_CLAUDE_API_KEY: \$\{\{ secrets\.CLAUDE_API_KEY \}\}", step)
    assert "vars.ANTHROPIC" not in step and "vars.CLAUDE" not in step, "never a variable"
    assert re.search(r"^\s*pick ANTHROPIC_API_KEY N1_ANTHROPIC_API_KEY N2_CLAUDE_API_KEY\s*$", step, re.M)
    loops = re.findall(r"for name in ([A-Z_ ]+); do", step)
    assert all("ANTHROPIC_API_KEY" in loop.split() for loop in loops[:2]), loops
    for said in re.findall(r'echo "([^"]*)"', step):
        assert "$ANTHROPIC_API_KEY" not in said and "N1_ANTHROPIC" not in said, said


def test_the_example_file_lists_the_key_empty_and_the_docs_name_it():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^ANTHROPIC_API_KEY=\s*$", example, re.M)
    assert re.search(r"^#LLM_PROVIDER=openai\s*$", example, re.M)
    for doc in ("CLAUDE.md", "docs/ops-runbook.md"):
        assert "ANTHROPIC_API_KEY" in (ROOT / doc).read_text(encoding="utf-8"), doc


def test_the_package_is_required_with_a_floor_and_imported_lazily():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^anthropic>=2\.3\.0\s*$", req, re.M)
    src = (ROOT / "claude_provider.py").read_text(encoding="utf-8")
    assert not re.search(r"^(import anthropic|from anthropic)", src, re.M), "imported inside the functions only"
