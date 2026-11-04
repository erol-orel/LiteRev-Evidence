"""The deploy installs the frontend CI built for the same commit (WP-34, A10-16).

The server ran `npm ci` and `vite build` at every deploy: minutes of silence on the SSH link,
a Node toolchain on the production machine, and a bundle nobody had tested. The CI job keeps
the `dist/` it built and tested, stamped with its commit (`.literev-build-sha`), the deploy job
copies it to `/opt/literev-frontend-ci`, and `deploy.sh` takes it only when the stamp is the
commit it has just checked out; otherwise (the manual `deploy` command, a missing copy,
another commit) it builds on the server as before.

The `frontend_build` block of `deploy.sh` runs here in bash, against a scratch git repository,
with a stand-in for npm that says when it was called.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"

pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git")),
                                reason="bash and git are needed")


def _block() -> str:
    text = DEPLOY.read_text(encoding="utf-8")
    return text[text.index("# >>> frontend_build"):text.index("# <<< frontend_build")]


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture()
def server(tmp_path):
    repo = tmp_path / "repo"
    (repo / "frontend").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "f.txt").write_text("A", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "A")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    npm_log = tmp_path / "npm.log"
    npm = bindir / "npm"
    npm.write_text(f"""#!/bin/bash
echo "$*" >> "{npm_log}"
if [ "$1" = run ] && [ "$2" = build ]; then
  mkdir -p dist/assets && echo '<html><title>built on the server</title></html>' > dist/index.html
  echo 'x' > dist/assets/app.js
fi
""", encoding="utf-8")
    npm.chmod(npm.stat().st_mode | stat.S_IXUSR)
    return {"repo": repo, "head": _git(repo, "rev-parse", "HEAD"), "npm_log": npm_log,
            "bin": bindir, "tmp": tmp_path}


def _ci_build(path: Path, sha: str) -> Path:
    (path / "assets").mkdir(parents=True)
    (path / "index.html").write_text("<html><title>built by CI</title></html>", encoding="utf-8")
    (path / "assets" / "app.js").write_text("x", encoding="utf-8")
    (path / ".literev-build-sha").write_text(sha + "\n", encoding="utf-8")
    return path


def _run(server, prebuilt: Path | None) -> subprocess.CompletedProcess:
    script = ("set -euo pipefail\n"
              f'REPO_DIR="{server["repo"]}"\nFRONTEND_DIR="$REPO_DIR/frontend"\n'
              + _block() +
              '\necho "SERVED=$(grep -o \'<title>.*</title>\' "$FRONTEND_DIR/dist/index.html")"\n'
              'echo "PWD=$(pwd)"\n')
    env = {**os.environ, "PATH": f"{server['bin']}:{os.environ['PATH']}"}
    env.pop("PREBUILT_FRONTEND", None)
    if prebuilt is not None:
        env["PREBUILT_FRONTEND"] = str(prebuilt)
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)


def test_the_build_ci_made_for_this_commit_is_taken_without_npm(server):
    ci = _ci_build(server["tmp"] / "ci", server["head"])
    p = _run(server, ci)
    assert p.returncode == 0, p.stderr
    assert "SERVED=<title>built by CI</title>" in p.stdout
    assert "sans npm sur le serveur" in p.stdout
    assert not server["npm_log"].exists()
    # the working directory after the block is the same in both branches
    assert f"PWD={server['repo'] / 'frontend'}" in p.stdout


def test_a_build_for_another_commit_is_not_taken(server):
    ci = _ci_build(server["tmp"] / "ci", "0" * 40)
    p = _run(server, ci)
    assert p.returncode == 0, p.stderr
    assert "SERVED=<title>built on the server</title>" in p.stdout
    assert "NOTE - pas de frontend construit par CI" in p.stdout
    assert server["npm_log"].read_text().splitlines() == ["ci --silent", "run build"]
    assert f"PWD={server['repo'] / 'frontend'}" in p.stdout


def test_without_a_copy_the_server_builds_as_before(server):
    p = _run(server, None)
    assert p.returncode == 0, p.stderr
    assert "SERVED=<title>built on the server</title>" in p.stdout
    assert "NOTE" not in p.stdout
    assert server["npm_log"].read_text().splitlines() == ["ci --silent", "run build"]


def test_a_copy_without_index_is_not_taken(server):
    ci = _ci_build(server["tmp"] / "ci", server["head"])
    (ci / "index.html").unlink()
    p = _run(server, ci)
    assert p.returncode == 0, p.stderr
    assert "SERVED=<title>built on the server</title>" in p.stdout


def test_the_stamp_never_reaches_nginx():
    # step 6 copies dist/* (no hidden files) to the folder nginx serves
    assert 'cp -r "$FRONTEND_DIR/dist/"* "$STAGING/"' in DEPLOY.read_text(encoding="utf-8")


def test_the_workflow_keeps_the_build_and_hands_it_to_the_deploy():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    ci_steps = wf["jobs"]["ci"]["steps"]
    names = [s.get("name", "") for s in ci_steps]
    stamp = ci_steps[names.index("Keep the built frontend for the deploy")]
    upload = ci_steps[names.index("Upload the built frontend")]
    deploy_if = wf["jobs"]["deploy"]["if"]
    assert stamp["if"] == upload["if"] == deploy_if == "github.event_name != 'pull_request'"
    assert ".literev-build-sha" in stamp["run"] and "GITHUB_SHA" in stamp["run"]
    assert upload["with"]["name"] == "frontend-dist" and upload["with"]["include-hidden-files"] is True
    assert names.index("Frontend install & build") < names.index("Keep the built frontend for the deploy")

    d_steps = wf["jobs"]["deploy"]["steps"]
    d_names = [s.get("name", "") for s in d_steps]
    download = d_steps[d_names.index("Download the frontend built by CI")]
    copy = d_steps[d_names.index("Copy the built frontend to the server")]
    deploy = d_steps[d_names.index("Deploy via SSH (runs deploy.sh on the server)")]
    assert download["with"]["name"] == "frontend-dist"
    assert d_names.index("Prepare SSH to the server") < d_names.index("Copy the built frontend to the server") \
        < d_names.index("Deploy via SSH (runs deploy.sh on the server)")
    assert '.literev-build-sha' in copy["run"] and '"$DEPLOY_SHA"' in copy["run"]
    assert "/opt/literev-frontend-ci" in copy["run"]
    assert "PREBUILT_FRONTEND=/opt/literev-frontend-ci" in deploy["run"]
