"""The nightly database backup (docs/ops-runbook.md, section 25).

`scripts/literev_backup.sh` is the source of `/usr/local/sbin/literev-backup.sh` on the server,
run at 02:30 UTC by `scripts/systemd/literev-backup.{service,timer}`. These tests read the
files and run the script against a throwaway folder, with a stub `pg_dump` and `pg_restore`,
so that the rules it promises hold: everything but the rows of `document_chunk`, the newest
seven kept, a refusal when the disk is short, the archive read back, and a status file that
says how it went. The first run on the server ended on `ls` exiting 2 under `pipefail` when no
dump existed yet: the empty folder is the first case here."""
import json
import os
import re
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "literev_backup.sh"
UNITS = ROOT / "scripts" / "systemd"


def _stub(bindir: Path, name: str, body: str) -> None:
    f = bindir / name
    f.write_text("#!/bin/bash\n" + body + "\n")
    f.chmod(f.stat().st_mode | stat.S_IXUSR)


ENV_TEXT = "DB_URL=postgresql+psycopg://u:secret@10.0.0.1:5432/literev\n"


def _run(tmp_path: Path, *, min_free_gb: str = "0", restore_ok: bool = True, keep: str = "7",
         env_text: str = ENV_TEXT, dump_ok: bool = True):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    args_log = tmp_path / "pg_dump.args"
    pgenv_log = tmp_path / "pg_dump.env"
    _stub(bindir, "pg_dump", f'echo "$@" > "{args_log}"\n'
          f'echo "$PGHOST $PGPORT $PGUSER $PGDATABASE" > "{pgenv_log}"\n'
          'while [ $# -gt 0 ]; do [ "$1" = -f ] && echo dump > "$2"; shift; done'
          + ("" if dump_ok else "\nexit 1"))
    _stub(bindir, "pg_restore", ('[ "$1" = -l ] && echo "3395; 0 17038 TABLE DATA public user_scenarios literev"\nexit 0')
          if restore_ok else "exit 1")
    env_file = tmp_path / "env"
    env_file.write_text(env_text)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
               LITEREV_BACKUP_DIR=str(tmp_path / "bk"), LITEREV_ENV_FILE=str(env_file),
               LITEREV_PYTHON="python3", LITEREV_BACKUP_MIN_FREE_GB=min_free_gb,
               LITEREV_BACKUP_KEEP=keep)
    p = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return p, args_log


def test_the_script_parses():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_the_first_night_with_an_empty_folder_writes_a_dump_and_a_status(tmp_path):
    p, args_log = _run(tmp_path)
    assert p.returncode == 0, p.stderr
    status = json.loads((tmp_path / "bk" / "last-status.json").read_text())
    assert status["ok"] is True and status["file"].startswith("literev-") and status["file"].endswith(".dump")
    assert status["tables_with_data"] == 1
    assert (tmp_path / "bk" / status["file"]).exists()
    args = args_log.read_text()
    # every table, but not the rows of the chunks; the password never reaches the arguments
    assert "--exclude-table-data=document_chunk" in args
    assert "-Fc" in args and "--no-owner" in args
    assert "secret" not in args and "secret" not in p.stdout + p.stderr
    assert args.count("--exclude-table-data") == 1 and "--exclude-table " not in args


def test_the_newest_seven_are_kept(tmp_path):
    bk = tmp_path / "bk"
    bk.mkdir()
    for day in range(1, 10):
        f = bk / f"literev-202610{day:02d}T0230Z.dump"
        f.write_text("old")
        os.utime(f, (1_700_000_000 + day * 86400,) * 2)
    p, _ = _run(tmp_path)
    assert p.returncode == 0, p.stderr
    dumps = sorted(f.name for f in bk.glob("literev-*.dump"))
    assert len(dumps) == 7
    # the six newest old ones and tonight's
    assert "literev-20261001T0230Z.dump" not in dumps and "literev-20261009T0230Z.dump" in dumps


def test_a_short_disk_refuses_and_says_so(tmp_path):
    p, _ = _run(tmp_path, min_free_gb="999999")
    assert p.returncode != 0
    status = json.loads((tmp_path / "bk" / "last-status.json").read_text())
    assert status["ok"] is False and "GB free" in status["error"]


def test_an_archive_that_does_not_read_back_is_a_failure(tmp_path):
    p, _ = _run(tmp_path, restore_ok=False)
    assert p.returncode != 0
    status = json.loads((tmp_path / "bk" / "last-status.json").read_text())
    assert status["ok"] is False and "read back" in status["error"]


def test_an_archive_that_does_not_read_back_never_takes_a_good_one_s_place(tmp_path):
    """A dump that fails its read-back keeps no `.dump` name and the rotation does not run:
    seven nights of unreadable archives leave the last seven good ones in place."""
    bk = tmp_path / "bk"
    bk.mkdir()
    for day in range(1, 8):
        (bk / f"literev-202610{day:02d}T0230Z.dump").write_text("good")
    p, _ = _run(tmp_path, restore_ok=False)
    assert p.returncode != 0
    assert len(list(bk.glob("literev-*.dump"))) == 7
    assert not list(bk.glob("*.partial")) and not list(bk.glob("*.list"))


def test_a_cut_dump_leaves_no_partial_file_and_says_it_failed(tmp_path):
    bk = tmp_path / "bk"
    bk.mkdir()
    (bk / "literev-20261001T0230Z.dump.partial").write_text("left by an older night")
    p, _ = _run(tmp_path, dump_ok=False)
    assert p.returncode != 0
    assert not list(bk.glob("*.partial"))
    status = json.loads((bk / "last-status.json").read_text())
    assert status["ok"] is False and status["error"] == "pg_dump"


def test_the_env_file_is_read_not_sourced(tmp_path):
    """The deploy writes secrets raw into the env file: a `$`, a space, a `;` or a `(` in one
    of them must neither break the backup nor run anything. DB_URL is read the way the API
    reads it (env_files._parse): `export`, one matched pair of quotes."""
    marker = tmp_path / "ran"
    env_text = ("SMTP_PASS=Ab$9x y;touch " + str(marker) + " (\n"
                "OTHER=$UNSET_VARIABLE\n"
                "export DB_URL='postgresql+psycopg://u:secret@10.0.0.2:5433/literev'\n")
    p, _ = _run(tmp_path, env_text=env_text)
    assert p.returncode == 0, p.stderr
    assert not marker.exists()
    assert (tmp_path / "pg_dump.env").read_text().split() == ["10.0.0.2", "5433", "u", "literev"]
    assert json.loads((tmp_path / "bk" / "last-status.json").read_text())["ok"] is True


def test_a_failure_before_the_dump_replaces_last_night_s_ok(tmp_path):
    """No DB_URL (or any early stop): the status says so, never yesterday's ok."""
    bk = tmp_path / "bk"
    bk.mkdir()
    (bk / "last-status.json").write_text('{"ok": true}\n')
    p, _ = _run(tmp_path, env_text="SMTP_PASS=x\n")
    assert p.returncode != 0
    status = json.loads((bk / "last-status.json").read_text())
    assert status["ok"] is False and "DB_URL" in status["error"]
    assert not list(bk.glob("literev-*.dump"))


def test_an_unexpected_stop_is_written_as_a_failure(tmp_path):
    """A step that stops the script outside fail() (here df, absent from PATH) still turns
    the status to ok: false, naming the step."""
    bk = tmp_path / "bk"
    bk.mkdir()
    (bk / "last-status.json").write_text('{"ok": true}\n')
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _stub(bindir, "df", "exit 3")
    p, _ = _run(tmp_path)
    assert p.returncode != 0
    status = json.loads((bk / "last-status.json").read_text())
    assert status["ok"] is False and "disk check" in status["error"]


def test_the_units_run_the_installed_script_every_night():
    service = (UNITS / "literev-backup.service").read_text()
    timer = (UNITS / "literev-backup.timer").read_text()
    assert "ExecStart=/usr/local/sbin/literev-backup.sh" in service
    assert re.search(r"^Type=oneshot$", service, re.M)
    assert re.search(r"^OnCalendar=\*-\*-\* 02:30:00 UTC$", timer, re.M)
    assert re.search(r"^Persistent=true$", timer, re.M)


def test_the_runbook_says_what_it_covers_and_what_it_does_not():
    runbook = (ROOT / "docs" / "ops-runbook.md").read_text()
    section = runbook[runbook.index("## 25."):]
    for words in ("scripts/literev_backup.sh", "document_chunk", "last-status.json",
                  "What this backup does not cover", "Hetzner"):
        assert words in section, words


def test_the_documented_cron_line_uses_the_api_venv():
    """The crontab line the runbook documents (section 30, the line to remove from the root
    crontab). It was read from docs/GESICA_User_Guide.md, kept as history since the built-in
    scenarios were removed (7 November 2026); the runbook is the maintained copy."""
    lines = [l for l in (ROOT / "docs" / "ops-runbook.md").read_text().splitlines()
             if "living_review_scheduler.py" in l and l.lstrip().startswith("0 0 ")]
    assert lines, "the runbook no longer documents the crontab line of the living review"
    for line in lines:
        assert "python3 living_review_scheduler.py" not in line
        assert "/opt/literev-api/.venv/bin/python living_review_scheduler.py" in line
        # the alert digests are subscribed to user scenarios: the nightly run must reach them
        # (`--all-scenarios`, the old name of `--user-scenarios`, runs the same watch)
        assert "--user-scenarios" in line
