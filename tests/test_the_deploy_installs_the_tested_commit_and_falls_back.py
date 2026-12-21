"""The deploy installs the commit CI tested, and falls back on the version before (WP-34).

`deploy.sh` pulled the head of `main` of the minute, which could be a commit merged since and
not yet tested; a deploy whose API did not come back left the site down until someone stepped
in, and a build that broke left on disk a code the process did not run. Now the deploy job
passes its run's commit (`DEPLOY_SHA`), the commit it replaces is noted, and the version before
comes back (code, dependencies, frontend) when a step fails before the restart, when the API
falls or stays silent for 10 minutes after it, or when the workflow's smoke test fails. A slow
start (28 October 2026: five and a half minutes behind a lock) is waited for, not rolled back.

The blocks of `deploy.sh` run here in bash, against a scratch git repository, with stand-ins
for curl, systemctl, pip and sleep. Both workflows reach the server through one SSH setup,
`scripts/ssh_to_server.sh`, which pins the host key when `DEPLOY_HOST_KEY` holds it.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy.sh"
WORKFLOWS = ROOT / ".github" / "workflows"

pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git")),
                                reason="bash and git are needed")


def _text() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def _block(name: str) -> str:
    text = _text()
    return text[text.index(f"# >>> {name}"):text.index(f"# <<< {name}")]


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / "f.txt").write_text(name, encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repos(tmp_path):
    """An origin with main at A-B-C and a branch commit X, and the server's clone at A."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    a, b, c = _commit(work, "A"), _commit(work, "B"), _commit(work, "C")
    _git(work, "checkout", "-q", "-b", "other")
    x = _commit(work, "X")
    _git(work, "checkout", "-q", "main")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(origin))
    server = tmp_path / "server"
    _git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(server))
    _git(server, "reset", "-q", "--hard", a)
    return {"server": server, "A": a, "B": b, "C": c, "X": x, "tmp": tmp_path}


def _run(script: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    full = {**os.environ, **(env or {})}
    for k in ("DEPLOY_SHA", "DEPLOY_PREV_SHA", "DEPLOY_REEXEC", "DEPLOY_ALLOW_OLDER"):
        if env is None or k not in env:
            full.pop(k, None)
    return subprocess.run(["bash", "-c", script], cwd=cwd, env=full, capture_output=True, text=True,
                          timeout=120)


def _checkout(repos, **env) -> subprocess.CompletedProcess:
    prev = repos["tmp"] / "prev"
    script = (f'set -euo pipefail\nPREV_FILE="{prev}"\n' + _block("deploy_commit")
              + '\ncheckout_deploy_target\n')
    return _run(script, env=env, cwd=repos["server"])


# ── The tested commit ───────────────────────────────────────────────────────────────────


def test_the_deploy_checks_out_the_tested_commit_and_notes_the_one_it_replaces(repos):
    r = _checkout(repos, DEPLOY_SHA=repos["B"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["B"]
    assert (repos["tmp"] / "prev").read_text().strip() == repos["A"]
    assert "main est déjà à" in r.stdout, "it says main is further"


def test_without_a_commit_the_deploy_takes_the_head_of_main(repos):
    r = _checkout(repos)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["C"]
    assert "main est déjà à" not in r.stdout


@pytest.mark.parametrize("which", ["X", "malformed"])
def test_a_commit_off_main_or_malformed_deploys_nothing(repos, which):
    sha = repos["X"] if which == "X" else "deadbeef; rm -rf /"
    r = _checkout(repos, DEPLOY_SHA=sha)
    assert r.returncode != 0
    assert "rien n'est déployé" in r.stdout
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["A"]


def test_relaunched_by_an_older_deploy_script_the_replaced_commit_is_orig_head(repos):
    # The older deploy.sh pulled main (ORIG_HEAD = the commit it replaced), then re-ran this one.
    _git(repos["server"], "pull", "-q", "--ff-only", "origin", "main")
    r = _checkout(repos, DEPLOY_SHA=repos["C"], DEPLOY_REEXEC="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repos["tmp"] / "prev").read_text().strip() == repos["A"]


def test_a_re_run_of_an_older_deploy_never_takes_production_back(repos):
    """Re-running an older "CI / Deploy" run passes its old commit: refused, nothing moves."""
    _git(repos["server"], "reset", "-q", "--hard", repos["C"])
    r = _checkout(repos, DEPLOY_SHA=repos["B"])
    assert r.returncode != 0
    assert "plus ancien que le commit en service" in r.stdout and "rien n'est déployé" in r.stdout
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["C"]
    assert not (repos["tmp"] / "prev").exists()


def test_an_older_commit_asked_by_name_is_installed(repos):
    _git(repos["server"], "reset", "-q", "--hard", repos["C"])
    r = _checkout(repos, DEPLOY_SHA=repos["B"], DEPLOY_ALLOW_OLDER="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["B"]
    assert "DEPLOY_ALLOW_OLDER=1" in r.stdout


def test_the_same_commit_deployed_again_is_not_an_older_one(repos):
    """A failed run re-run while its commit is live (or the re-exec's second pass) goes on."""
    _git(repos["server"], "reset", "-q", "--hard", repos["B"])
    r = _checkout(repos, DEPLOY_SHA=repos["B"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["B"]


def _checkout_with_refusals(repos, refusals: int, **env) -> subprocess.CompletedProcess:
    """The block, with a `git` whose first `refusals` fetches GitHub refuses."""
    prev, count = repos["tmp"] / "prev", repos["tmp"] / "fetches"
    count.write_text("0")
    fake_git = (
        "git() {\n"
        "  if [ \"$1\" = fetch ]; then\n"
        f"    n=$(( $(cat {count}) + 1 )); echo $n > {count}\n"
        f"    if [ $n -le {refusals} ]; then echo 'git@github.com: Permission denied (publickey).' >&2; return 128; fi\n"
        "  fi\n"
        "  command git \"$@\"\n"
        "}\n")
    script = (f'set -euo pipefail\nPREV_FILE="{prev}"\n' + fake_git + _block("deploy_commit")
              + '\ncheckout_deploy_target\n')
    return _run(script, env={"DEPLOY_FETCH_WAIT": "0", **env}, cwd=repos["server"])


def test_a_fetch_github_refuses_is_tried_again(repos):
    r = _checkout_with_refusals(repos, 2, DEPLOY_SHA=repos["B"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("nouvel essai") == 2
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["B"]


def test_a_fetch_refused_every_time_deploys_nothing(repos):
    r = _checkout_with_refusals(repos, 99, DEPLOY_SHA=repos["B"], DEPLOY_FETCH_TRIES="3")
    assert r.returncode != 0
    assert "refusé 3 fois" in r.stdout and "rien n'est déployé" in r.stdout
    assert _git(repos["server"], "rev-parse", "HEAD") == repos["A"]
    assert (repos["tmp"] / "fetches").read_text().strip() == "3"


def test_the_note_survives_the_re_exec(repos):
    r = _checkout(repos, DEPLOY_SHA=repos["C"], DEPLOY_PREV_SHA=repos["B"], DEPLOY_REEXEC="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (repos["tmp"] / "prev").read_text().strip() == repos["B"]


# ── The fall back ───────────────────────────────────────────────────────────────────────

_SYSTEMCTL = """#!/bin/bash
case "$*" in
  *"is-active"*) echo "${STUB_STATE:-active}" ;;
  *"NRestarts"*)
    n=$(cat "$STUB_DIR/nrestarts" 2>/dev/null || echo 0)
    if [ -n "${STUB_CRASHING:-}" ]; then n=$((n + 1)); echo "$n" > "$STUB_DIR/nrestarts"; fi
    echo "$n" ;;
  *) echo "systemctl $*" >> "$STUB_DIR/calls" ;;
esac
"""
# The version before answers at once; the new one after STUB_OK_AFTER calls, or never.
_CURL = """#!/bin/bash
if [ "$(git -C "$REPO_DIR" rev-parse HEAD)" = "$STUB_PREV" ]; then echo '{"status":"ok"}'; exit 0; fi
n=$(( $(cat "$STUB_DIR/curls" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STUB_DIR/curls"
if [ -n "${STUB_OK_AFTER:-}" ] && [ "$n" -ge "$STUB_OK_AFTER" ]; then echo '{"status":"ok"}'; exit 0; fi
exit 7
"""
_PIP = """#!/bin/bash
echo "pip $*" >> "$STUB_DIR/calls"
"""


@pytest.fixture()
def server(repos):
    """The server at C, which replaced B; the frontend switched by this deploy; stand-ins."""
    tmp = repos["tmp"]
    srv = repos["server"]
    _git(srv, "reset", "-q", "--hard", repos["C"])
    (srv / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    stub = tmp / "stub"
    bindir = tmp / "bin"
    stub.mkdir()
    bindir.mkdir()
    for name, body in (("systemctl", _SYSTEMCTL), ("curl", _CURL), ("pip", _PIP), ("pip3", _PIP),
                       ("sleep", "#!/bin/bash\n")):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    nginx = tmp / "www"
    (nginx / "new").mkdir(parents=True)
    (nginx / "new" / "index.html").write_text("new", encoding="utf-8")
    (nginx / "old").mkdir()
    (nginx / "old" / "index.html").write_text("old", encoding="utf-8")
    prev_file = tmp / "prev"
    prev_file.write_text(repos["B"] + "\n", encoding="utf-8")
    head = (f'set -euo pipefail\nREPO_DIR="{srv}"\nNGINX_ROOT="{nginx}/new"\nPREVIOUS="{nginx}/old"\n'
            f'FAILED_FRONTEND="{nginx}/failed"\nPREV_FILE="{prev_file}"\nVENV_PIP=pip\n')
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "STUB_DIR": str(stub), "REPO_DIR": str(srv),
           "STUB_PREV": repos["B"]}
    return {"head": head, "env": env, "stub": stub, "nginx": nginx, **repos}


def _step8() -> str:
    text = _text()
    start = text.index("BEFORE_RESTART=0\nsystemctl restart literev-api\n")
    end = text.index('echo "  Service : $(systemctl is-active literev-api)"')
    return text[start:end]


def _restart(server, **env) -> tuple[subprocess.CompletedProcess, list[str]]:
    script = server["head"] + _block("deploy_rollback") + "\nFRONTEND_SWAPPED=1\n" + _step8() + "\necho REACHED-END\n"
    r = _run(script, env={**server["env"], **env})
    calls_file = server["stub"] / "calls"
    calls = calls_file.read_text().splitlines() if calls_file.exists() else []
    return r, calls


def _served(server) -> str:
    return (server["nginx"] / "new" / "index.html").read_text()


def test_an_api_that_answers_keeps_the_new_version(server):
    r, calls = _restart(server, STUB_OK_AFTER="3")
    assert r.returncode == 0 and "REACHED-END" in r.stdout, r.stdout + r.stderr
    assert _git(server["server"], "rev-parse", "HEAD") == server["C"]
    assert calls == ["systemctl restart literev-api"]
    assert _served(server) == "new"


def test_an_api_that_falls_brings_the_version_before_back(server):
    r, calls = _restart(server, STUB_CRASHING="1")
    assert r.returncode == 1 and "REACHED-END" not in r.stdout, r.stdout + r.stderr
    assert "après 180 s" in r.stdout, "a fall is not waited for beyond the first 180 s"
    assert "démarrage lent" not in r.stdout
    assert _git(server["server"], "rev-parse", "HEAD") == server["B"]
    assert "pip install -q -r" in "\n".join(calls), "the dependencies of the version before"
    # ...at the versions of its own constraints.txt when it has one (this scratch commit has none).
    block = _block("deploy_rollback")
    assert ('if [ -f "$REPO_DIR/constraints.txt" ]; then\n      "$VENV_PIP" install -q -r '
            '"$REPO_DIR/requirements.txt" -c "$REPO_DIR/constraints.txt"') in block
    assert calls.count("systemctl restart literev-api") == 2
    assert _served(server) == "old" and (server["nginx"] / "failed" / "index.html").read_text() == "new"
    assert "OK - la version d'avant répond" in r.stdout


def test_a_slow_start_is_waited_for_and_kept(server):
    # 150 calls of two seconds: five minutes, past the first 180 s.
    r, calls = _restart(server, STUB_OK_AFTER="150")
    assert r.returncode == 0 and "REACHED-END" in r.stdout, r.stdout + r.stderr
    assert "démarrage" in r.stdout and "Attente jusqu'à 10 min" in r.stdout
    assert _git(server["server"], "rev-parse", "HEAD") == server["C"]
    assert calls == ["systemctl restart literev-api"] and _served(server) == "new"


def test_an_api_silent_for_ten_minutes_brings_the_version_before_back(server):
    r, calls = _restart(server)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "après 600 s" in r.stdout
    assert _git(server["server"], "rev-parse", "HEAD") == server["B"] and _served(server) == "old"


# A clock that moves seven seconds per reading: an API that accepts the connection and does not
# answer, each curl waiting its five seconds before the two of the pause.
_SLOW_CLOCK = """#!/bin/bash
if [ "$1" = "+%s" ]; then
  n=$(( $(cat "$STUB_DIR/clock" 2>/dev/null || echo 1000000) + 7 )); echo "$n" > "$STUB_DIR/clock"; echo "$n"
else
  exec /bin/date "$@"
fi
"""


def test_the_wait_follows_the_clock_when_each_try_is_slow(server):
    (server["tmp"] / "bin" / "date").write_text(_SLOW_CLOCK, encoding="utf-8")
    (server["tmp"] / "bin" / "date").chmod(0o755)
    r, calls = _restart(server)
    assert r.returncode == 1, r.stdout + r.stderr
    waited = int(re.search(r"ne répond pas après (\d+) s", r.stdout).group(1))
    assert 600 <= waited < 610, "ten minutes of the clock, not three hundred tries"
    tries = int((server["stub"] / "curls").read_text())
    assert tries <= 90, f"{tries} tries: counted two seconds each, the wait would have lasted 35 minutes"
    assert _git(server["server"], "rev-parse", "HEAD") == server["B"], "and the version before comes back"


def test_a_failure_before_the_restart_restores_the_files_and_restarts_nothing(server):
    script = (server["head"] + _block("deploy_rollback")
              + '\nFRONTEND_SWAPPED=1\nrestore_previous "échec avant le redémarrage"\n')
    r = _run(script, env=server["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    calls = (server["stub"] / "calls").read_text().splitlines()
    assert not [c for c in calls if c.startswith("systemctl restart")]
    assert _git(server["server"], "rev-parse", "HEAD") == server["B"] and _served(server) == "old"


def test_the_exit_trap_restores_only_before_the_restart():
    text = _text()
    trap = text.index("trap on_deploy_exit EXIT")
    assert text.index("exec bash \"$REPO_DIR/deploy.sh\"") < trap < text.index('echo "[2/8]')
    handler = text[text.index("on_deploy_exit() {"):trap]
    assert '[ "${BEFORE_RESTART:-0}" = 1 ]' in handler and "restore_previous" in handler
    step8 = text[text.index('echo "[8/8]'):]
    assert step8.index("BEFORE_RESTART=0") < step8.index("\nsystemctl restart literev-api\n")
    swap = text[text.index('echo "[6/8]'):text.index('echo "[7/8]')]
    assert 'mv "$STAGING" "$NGINX_ROOT"\nFRONTEND_SWAPPED=1\n' in swap


def test_the_rollback_mode_comes_before_any_step(server):
    text = _text()
    top = text[:text.index("# ── 1. Git")]
    assert 'if [ "${1:-}" = "--rollback" ]; then' in top
    top = (top.replace('REPO_DIR="/opt/literev-api"', f'REPO_DIR="{server["server"]}"')
           .replace('NGINX_ROOT="/var/www/literev-frontend"', f'NGINX_ROOT="{server["nginx"]}/new"'))
    top = top.replace('PREVIOUS="${NGINX_ROOT}.prev"', f'PREVIOUS="{server["nginx"]}/old"')
    top = top.replace('PREV_FILE="$REPO_DIR/.git/literev-deploy-prev"', f'PREV_FILE="{server["tmp"]}/prev"')
    top = top.replace('VENV_PIP="$REPO_DIR/.venv/bin/pip"', 'VENV_PIP="pip"')
    script = server["tmp"] / "top.sh"
    script.write_text(top + "\necho NOT-REACHED\n", encoding="utf-8")
    r = subprocess.run(["bash", str(script), "--rollback"], env={**os.environ, **server["env"]},
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "NOT-REACHED" not in r.stdout
    assert _git(server["server"], "rev-parse", "HEAD") == server["B"] and _served(server) == "old"


# ── The order of the steps ──────────────────────────────────────────────────────────────


def test_the_migrations_run_after_the_build_and_the_syntax_check_reads_api():
    text = _text()
    assert text.index('echo "[4/8] Build frontend..."') < text.index('echo "[5/8] Migrations alembic') \
        < text.index('echo "[6/8]')
    assert '"$REPO_DIR"/api/*.py' in text[text.index('echo "[2/8]'):text.index('echo "[3/8]')]


# ── The workflows ───────────────────────────────────────────────────────────────────────


def _wf(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["deploy.yml", "server-command.yml"])
def test_the_workflows_read_only_and_time_out(name):
    text = _wf(name)
    assert re.search(r"^permissions:\n  contents: read\n", text, re.M)
    jobs = re.findall(r"^  [a-z]+:\n    name: ", text, re.M)
    assert jobs and text.count("    timeout-minutes: ") == len(jobs)


@pytest.mark.parametrize("name", ["deploy.yml", "server-command.yml"])
def test_every_ssh_goes_through_the_one_setup(name):
    text = _wf(name)
    assert "run: bash scripts/ssh_to_server.sh" in text
    assert "HOST_KEY: ${{ secrets.DEPLOY_HOST_KEY || vars.DEPLOY_HOST_KEY }}" in text
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "StrictHostKeyChecking" in line or "deploy_key" in line]
    calls = [line.strip() for line in code if re.search(r"(^|\| |run: )ssh ", line.strip())]
    assert calls and all(re.search(r"\bssh literev\b", c) for c in calls), calls


def test_the_deploy_job_passes_its_commit_and_rolls_back_on_a_failed_smoke_test():
    text = _wf("deploy.yml")
    deploy = text[text.index("- name: Deploy via SSH"):text.index("- name: Smoke test")]
    assert "DEPLOY_SHA: ${{ github.sha }}" in deploy and "id: deploy" in deploy
    assert "grep -Eqx '[0-9a-f]{40}'" in deploy
    # and the frontend CI built for it (tests/test_the_deploy_installs_the_frontend_ci_built.py)
    assert 'DEPLOY_SHA=$DEPLOY_SHA PREBUILT_FRONTEND=/opt/literev-frontend-ci bash deploy.sh' in deploy
    rollback = text[text.index("- name: Roll back when the smoke test fails"):]
    assert "if: failure() && steps.deploy.outcome == 'success' && steps.smoke.outcome == 'failure'" in rollback
    assert "bash deploy.sh --rollback" in rollback
    assert "id: smoke" in text[text.index("- name: Smoke test"):text.index("- name: Roll back")]


def test_the_server_command_migrates_with_the_venv_and_lost_its_dead_option():
    text = _wf("server-command.yml")
    assert "migrate)  echo 'cmd=cd /opt/literev-api && .venv/bin/python -m alembic upgrade head'" in text
    assert "set-s2-key" not in text
    assert "SEMANTIC_SCHOLAR_API_KEY" not in text


# ── The SSH setup ───────────────────────────────────────────────────────────────────────


@pytest.fixture()
def host_key(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen is needed")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "hk")], check=True)
    return (tmp_path / "hk.pub").read_text().split()[:2]


def _setup(tmp_path, host_key_value: str | None, host: str = "203.0.113.9", **extra: str):
    env = {**os.environ, "SSH_KEY": "-----BEGIN KEY-----\nx\n-----END KEY-----", "DEPLOY_HOST": host,
           "DEPLOY_USER": "deployer", "SSH_DIR": str(tmp_path / "ssh"), **extra}
    env.pop("HOST_KEY", None)
    if "REQUIRE_HOST_KEY" not in extra:
        env.pop("REQUIRE_HOST_KEY", None)
    if host_key_value is not None:
        env["HOST_KEY"] = host_key_value
    return subprocess.run(["bash", str(ROOT / "scripts" / "ssh_to_server.sh")], env=env,
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("form", ["bare", "with host", "two lines"])
def test_a_set_host_key_is_pinned(tmp_path, host_key, form):
    kt, kb = host_key
    value = {"bare": f"{kt} {kb}", "with host": f"203.0.113.9 {kt} {kb}",
             "two lines": f"# from ssh-keyscan\r\n203.0.113.9 {kt} {kb}\r\n"}[form]
    r = _setup(tmp_path, value)
    assert r.returncode == 0, r.stdout + r.stderr
    d = tmp_path / "ssh"
    assert (d / "known_hosts_literev").read_text() == f"literev-prod {kt} {kb}\n"
    config = (d / "config").read_text()
    assert "StrictHostKeyChecking yes" in config and "HostKeyAlias literev-prod" in config
    assert "ServerAliveInterval 30" in config and "HostName 203.0.113.9" in config
    assert oct((d / "deploy_key").stat().st_mode & 0o777) == "0o600"
    assert "203.0.113.9" not in r.stdout + r.stderr, "the host stays out of the log"


def test_an_unreadable_host_key_stops_the_run(tmp_path, host_key):
    r = _setup(tmp_path, "not a key")
    assert r.returncode != 0 and "::error::" in r.stdout


def test_without_a_host_key_the_first_one_is_accepted_with_a_warning(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen is needed")
    # The loopback answers at once (refused, or a local sshd): no ten-second wait on a dead address.
    r = _setup(tmp_path, None, host="127.0.0.1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "::warning::DEPLOY_HOST_KEY is not set" in r.stdout
    assert "StrictHostKeyChecking accept-new" in (tmp_path / "ssh" / "config").read_text()
    assert "127.0.0.1" not in r.stdout + r.stderr


def test_a_required_host_key_that_is_missing_stops_before_any_connection(tmp_path):
    """DEPLOY_REQUIRE_HOST_KEY=1: no pinned key, no SSH entry, so no secret is ever sent."""
    r = _setup(tmp_path, None, host="127.0.0.1", REQUIRE_HOST_KEY="1")
    assert r.returncode != 0 and "::error::DEPLOY_HOST_KEY is not set" in r.stdout
    assert not (tmp_path / "ssh" / "config").exists()
    assert "127.0.0.1" not in r.stdout + r.stderr


def test_without_a_host_key_the_run_summary_says_it_was_not_checked(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen is needed")
    summary = tmp_path / "summary.md"
    r = _setup(tmp_path, None, host="127.0.0.1", GITHUB_STEP_SUMMARY=str(summary))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "host key was not checked" in summary.read_text()


@pytest.mark.parametrize("name", ["deploy.yml", "server-command.yml", "demo-video.yml"])
def test_every_workflow_can_require_the_host_key(name):
    text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    assert "REQUIRE_HOST_KEY: ${{ vars.DEPLOY_REQUIRE_HOST_KEY }}" in text
