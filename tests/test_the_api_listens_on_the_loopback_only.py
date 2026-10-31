"""The API listens on the loopback only: every deploy brings `--host 0.0.0.0` back to 127.0.0.1.

Production, 31 October 2026: the first read of the proxy (deploy.sh's proxy_report, WP-15)
found `--host 0.0.0.0` in the unit, ufw inactive and the firewall's INPUT policy on ACCEPT.
The API answered on port 8000 of the public address, in plain HTTP and without nginx: no
TLS, none of its headers, none of its upload limit, and the client wrote the last rank of
X-Forwarded-For itself, the one `client_ip` reads for the rate limit. nginx reaches the API
on 127.0.0.1:8000 and the deploy on localhost: nothing needs another address.

What this file pins, on deploy.sh's step `api_unit_host`, run for real by bash against
sandbox unit files and a stand-in systemctl:

- the `0.0.0.0` that follows `--host` (or `--host=`) becomes 127.0.0.1 in the unit file that
  carries it, and nothing else of any file changes, its mode included (override.conf
  carries secrets: 0600 stays 0600);
- nothing of a unit file is ever printed but its path;
- the change is reloaded once, then the ExecStart in force is read back; when the reload is
  refused, or the ExecStart in force does not say `--host 127.0.0.1`, the files are put back;
- a second deploy finds it in place and reloads nothing; another address is left alone and
  named; without systemctl nothing is touched;
- the step runs after the forwarded drop-in and before the restart, which applies it, and can
  never fail the deploy.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy.sh"

SECRET = "sk-hunter2-not-a-key"
UNIT = (
    "[Unit]\nDescription=LiteRev API\n\n[Service]\nUser=literev\n"
    "WorkingDirectory=/opt/literev-api\nEnvironmentFile=/etc/literev-api.env\n"
    "ExecStart=/opt/literev-api/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1\n"
    "Restart=always\n\n[Install]\nWantedBy=multi-user.target\n"
)
OVERRIDE = f'[Service]\nEnvironment="OPENAI_API_KEY={SECRET}"\n'


def _deploy_text() -> str:
    return DEPLOY.read_text(encoding="utf-8")


def _step_text() -> str:
    text = _deploy_text()
    start, end = text.index("# >>> api_unit_host"), text.index("# <<< api_unit_host")
    return text[start:end]


def test_the_step_runs_after_the_forwarded_drop_in_and_before_the_restart():
    text = _deploy_text()
    step8 = text[text.index('echo "[8/8]'):]
    call = "\nbind_api_to_loopback || true\n"
    assert step8.count(call) == 1, "called once, and never able to fail the deploy"
    assert step8.index("# <<< api_unit_forwarded") < step8.index(call) \
        < step8.index("\nsystemctl restart literev-api\n"), "the restart applies it"


def test_the_step_never_prints_a_unit_file():
    code = "\n".join(line for line in _step_text().splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("systemctl cat", "cat \"$f", "cat $f", "/proc/", "-p Environment",
                      "echo \"$files", "head ", "tail "):
        assert forbidden not in code, forbidden
    seds = re.findall(r"\bsed\b[^\n]*", code)
    assert len(seds) == 1 and "-i.literev-host" in seds[0], seds
    assert "s/--host([= ])0\\.0\\.0\\.0([^0-9.]|$)/--host\\1" in code, "the one word after --host, no other"


_SYSTEMCTL_STUB = r"""#!/bin/bash
echo "systemctl $*" >> "$CALLS"
case "$*" in
  *"-p FragmentPath -p DropInPaths"*)
    printf '%s\n%s\n' "$STUB_FRAGMENT" "$STUB_DROPINS" ;;
  *"-p ExecStart"*)
    line=""
    for f in $STUB_FRAGMENT $STUB_DROPINS; do
      [ -f "$f" ] || continue
      l=$(grep '^ExecStart=.' "$f" | tail -n 1 || true)
      [ -n "$l" ] && line=${l#ExecStart=}
    done
    [ -n "${STUB_EXECSTART:-}" ] && line="$STUB_EXECSTART"
    [ -n "$line" ] || exit 0
    echo "{ path=/opt/literev-api/.venv/bin/uvicorn ; argv[]=$line ; ignore_errors=no ; start_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }" ;;
  daemon-reload)
    [ -z "${RELOAD_FAILS:-}" ] || exit 1 ;;
esac
exit 0
"""

PATHS = "systemctl show literev-api -p FragmentPath -p DropInPaths --value"
EXECSTART = "systemctl show literev-api -p ExecStart --value"
RELOAD = "systemctl daemon-reload"


@pytest.fixture()
def host_step(tmp_path):
    """deploy.sh's api_unit_host step, run by bash against a sandbox unit (its main file and
    an override.conf that carries a secret, mode 0600) and a stand-in systemctl that names
    them, reads ExecStart from them as systemd would after a reload, and logs its calls."""
    bash = shutil.which("bash")
    if not bash or not shutil.which("sed"):
        pytest.skip("bash and sed are needed")
    etc = tmp_path / "etc" / "systemd" / "system"
    (etc / "literev-api.service.d").mkdir(parents=True)
    unit = etc / "literev-api.service"
    override = etc / "literev-api.service.d" / "override.conf"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemctl").write_text(_SYSTEMCTL_STUB, encoding="utf-8")
    (bindir / "systemctl").chmod(0o755)
    bare = tmp_path / "bare"
    bare.mkdir()
    script = tmp_path / "host.sh"
    script.write_text("set -euo pipefail\n" + _step_text() + "echo END\n", encoding="utf-8")
    calls = tmp_path / "calls.log"

    def write(unit_text: str = UNIT, override_text: str = OVERRIDE) -> None:
        unit.write_text(unit_text, encoding="utf-8")
        unit.chmod(0o644)
        override.write_text(override_text, encoding="utf-8")
        override.chmod(0o600)

    def run(reload_fails: bool = False, execstart: str = "", no_systemctl: bool = False) -> tuple[str, list[str]]:
        calls.write_text("", encoding="utf-8")
        path = str(bare) if no_systemctl else f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        env = {"PATH": path, "CALLS": str(calls), "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
               "STUB_FRAGMENT": str(unit), "STUB_DROPINS": str(override), "STUB_EXECSTART": execstart}
        if reload_fails:
            env["RELOAD_FAILS"] = "1"
        done = subprocess.run([bash, str(script)], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and done.stdout.endswith("END\n"), (done.stdout, done.stderr)
        assert SECRET not in done.stdout + done.stderr, "nothing of a unit file is printed"
        assert not list(etc.rglob("*.literev-host")), "no copy is left behind"
        return done.stdout, calls.read_text(encoding="utf-8").splitlines()

    write()
    return run, write, unit, override


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_unit_on_every_address_is_brought_to_the_loopback(host_step):
    run, _write, unit, override = host_step
    out, calls = run()
    assert unit.read_text(encoding="utf-8") == UNIT.replace("--host 0.0.0.0", "--host 127.0.0.1")
    assert override.read_text(encoding="utf-8") == OVERRIDE and _mode(override) == 0o600
    assert _mode(unit) == 0o644
    assert calls == [PATHS, RELOAD, EXECSTART], calls
    assert f"OK - unité : --host 0.0.0.0 devenu --host 127.0.0.1 ({unit}), daemon-reload fait" in out, out


def test_the_override_that_carries_the_secrets_keeps_its_mode(host_step):
    run, write, unit, override = host_step
    moved = OVERRIDE + "ExecStart=\nExecStart=/opt/literev-api/.venv/bin/uvicorn main:app --host=0.0.0.0 --port 8000\n"
    write(unit_text=UNIT.replace("--host 0.0.0.0", "--host 0.0.0.0 --log-level info"), override_text=moved)
    before_unit = unit.read_text(encoding="utf-8")
    out, calls = run()
    assert override.read_text(encoding="utf-8") == moved.replace("--host=0.0.0.0", "--host=127.0.0.1")
    assert _mode(override) == 0o600, "the file that carries the secrets stays readable by root alone"
    # The main file's ExecStart is reset by the override, but it said 0.0.0.0 too: both move.
    assert unit.read_text(encoding="utf-8") == before_unit.replace("--host 0.0.0.0", "--host 127.0.0.1")
    assert calls == [PATHS, RELOAD, EXECSTART], calls
    assert "OK - unité : --host 0.0.0.0 devenu --host 127.0.0.1" in out, out


def test_a_second_deploy_changes_nothing(host_step):
    run, _write, unit, _override = host_step
    run()
    after = unit.read_text(encoding="utf-8")
    out, calls = run()
    assert unit.read_text(encoding="utf-8") == after
    assert calls == [PATHS, EXECSTART], "nothing to reload"
    assert "OK - unité : uvicorn n'écoute que sur 127.0.0.1 (--host 127.0.0.1), déjà en place" in out, out


def test_a_refused_daemon_reload_puts_the_files_back(host_step):
    run, _write, unit, override = host_step
    out, calls = run(reload_fails=True)
    assert unit.read_text(encoding="utf-8") == UNIT and override.read_text(encoding="utf-8") == OVERRIDE
    assert _mode(unit) == 0o644 and _mode(override) == 0o600
    assert calls == [PATHS, RELOAD, RELOAD], "reloaded on the files put back"
    assert "AVERTISSEMENT : unité : adresse d'écoute non changée" in out, out
    assert "fichiers d'avant remis" in out, out


def test_an_execstart_still_on_every_address_puts_the_files_back(host_step):
    """The reload went through, but the ExecStart in force still says 0.0.0.0 (a file the
    paths did not name, a later drop-in): the change did not take, and is undone."""
    run, _write, unit, _override = host_step
    out, calls = run(execstart="/opt/literev-api/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000")
    assert unit.read_text(encoding="utf-8") == UNIT
    assert calls == [PATHS, RELOAD, EXECSTART, RELOAD], calls
    assert "AVERTISSEMENT : unité : adresse d'écoute non changée" in out, out


def test_an_execstart_on_every_address_that_no_file_carries_is_named(host_step):
    run, write, unit, _override = host_step
    write(unit_text=UNIT.replace("--host 0.0.0.0", "--host $LISTEN"))
    out, calls = run(execstart="/opt/literev-api/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000")
    assert unit.read_text(encoding="utf-8") == UNIT.replace("--host 0.0.0.0", "--host $LISTEN")
    assert RELOAD not in calls, calls
    assert "ATTENTION - unité : --host 0.0.0.0 en vigueur, mais aucun fichier de l'unité ne le porte" in out, out


@pytest.mark.parametrize("other", ["--host 10.0.0.5", "--host 0.0.0.01", "--host=::"])
def test_another_address_is_left_alone_and_named(host_step, other):
    run, write, unit, _override = host_step
    text = UNIT.replace("--host 0.0.0.0", other)
    write(unit_text=text)
    out, calls = run()
    assert unit.read_text(encoding="utf-8") == text
    assert RELOAD not in calls, calls
    assert f"NOTE - unité : {other} laissé tel quel : seul --host 0.0.0.0 est ramené à 127.0.0.1" in out, out


def test_without_a_host_uvicorn_s_default_is_the_loopback(host_step):
    run, write, unit, _override = host_step
    text = UNIT.replace(" --host 0.0.0.0", "")
    write(unit_text=text)
    out, calls = run()
    assert unit.read_text(encoding="utf-8") == text and RELOAD not in calls
    assert "OK - unité : uvicorn n'écoute que sur 127.0.0.1 (sans --host, sa valeur par défaut), déjà en place" in out, out


def test_without_systemctl_nothing_is_touched(host_step):
    run, _write, unit, _override = host_step
    out, calls = run(no_systemctl=True)
    assert unit.read_text(encoding="utf-8") == UNIT and calls == []
    assert "AVERTISSEMENT : unité : systemctl introuvable, adresse d'écoute non vérifiée." in out, out


def test_uvicorn_s_own_default_is_the_loopback():
    uvicorn = pytest.importorskip("uvicorn")
    from uvicorn.main import main as uvicorn_cli
    option = next(p for p in uvicorn_cli.params if p.name == "host")
    assert option.default == "127.0.0.1", "a unit without --host listens on the loopback"
    assert uvicorn.Config(app="main:app", log_config=None).host == "127.0.0.1"
