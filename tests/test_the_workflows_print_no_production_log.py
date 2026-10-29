"""The GitHub Actions workflows of this public repository print no production log.

A workflow run's log is readable by anyone on a public repository. The manual server
command offered a `logs` option (one hundred lines of the API journal, with client
addresses and whatever error text the API produced) and a `pipeline-status` option (tails
of three log files), its `diagnose` option printed the journal through `diagnose_502.sh`,
and the deploy smoke test printed the whole `/health` body (audit, A11-05). The options
are gone, the diagnostic runs in a public mode that prints states and counts, and the
smoke test prints the verdict of `scripts/check_health.py`, which names a missing table
and nothing else. This test keeps them out.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_there_are_workflows_to_check():
    assert WORKFLOWS, "no workflow found: did the directory move?"


def test_no_workflow_prints_a_journal_or_a_log_file():
    offending = []
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if "journalctl" in line or re.search(r"\b(cat|tail|head)\s+(-\S+\s+)*/tmp/", line):
                offending.append(f"{path.name}:{i}: {line.strip()[:100]}")
    assert not offending, "\n".join(offending)


def test_only_the_owner_runs_the_server_command():
    """The `custom` option runs any shell command on the production server. A private
    repository on this plan offers no required reviewer on the environment, so the job
    itself runs only when the repository owner started it, and re-ran it."""
    text = (ROOT / ".github" / "workflows" / "server-command.yml").read_text(encoding="utf-8")
    job = text[text.index("jobs:"):]
    guard = re.search(r"^\s+if:\s*(.+)$", job[:job.index("environment: production-admin")], flags=re.M)
    assert guard, "the server command job has no owner guard before its environment"
    assert "github.actor == github.repository_owner" in guard.group(1)
    assert "github.triggering_actor == github.repository_owner" in guard.group(1)


def test_the_server_command_has_no_log_option():
    text = (ROOT / ".github" / "workflows" / "server-command.yml").read_text(encoding="utf-8")
    options = re.findall(r"^\s+- ([a-z0-9-]+)\s*(?:#.*)?$", text, flags=re.M)
    assert options, "the choice list of the server command was not found"
    for gone in ("logs", "pipeline-status"):
        assert gone not in options, f"the `{gone}` option prints production output into a public log"
        assert not re.search(rf"^\s+{re.escape(gone)}\)", text, flags=re.M), gone


def test_the_diagnostic_runs_in_its_public_mode_from_the_workflow():
    text = (ROOT / ".github" / "workflows" / "server-command.yml").read_text(encoding="utf-8")
    assert re.search(r"diagnose\)\s+echo 'cmd=LITEREV_DIAG_PUBLIC=1 bash ", text), text
    script = (ROOT / "diagnose_502.sh").read_text(encoding="utf-8")
    assert 'PUBLIC="${LITEREV_DIAG_PUBLIC:-}"' in script
    # The line that prints the journal sits in the `else` branch of the public-mode test.
    lines = script.splitlines()
    dumps = [i for i, line in enumerate(lines) if "journalctl" in line and "-n 50" in line]
    assert dumps, "the by-hand branch should still print the journal"
    for i in dumps:
        assert lines[i - 1].strip() == "else", f"line {i + 1} prints the journal unconditionally"
        assert any('if [ -n "$PUBLIC" ]' in l for l in lines[max(0, i - 6):i]), f"line {i + 1}"


def test_the_deploy_smoke_test_prints_the_verdict_not_the_body():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert "check_health.py" in text
    assert not re.search(r"cat\s+/tmp/literev_health\.json", text)
