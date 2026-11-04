"""Every workflow names its runner image and runs actions on a supported runtime (WP-27).

`runs-on: ubuntu-latest` moved to a new image whenever GitHub moved the label, and the runner
warned on every run that checkout@v4, setup-python@v5, setup-node@v4 and cache@v4 target
Node.js 20, which is deprecated (A10-15). A runner changes now when its line changes.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = sorted((Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"))

#: The first major of each action that runs on Node.js 24.
NODE24_FROM = {"actions/checkout": 5, "actions/setup-python": 6, "actions/setup-node": 5,
               "actions/cache": 5, "actions/upload-artifact": 6, "actions/download-artifact": 6}


@pytest.mark.parametrize("wf", WORKFLOWS, ids=lambda p: p.name)
def test_the_runner_image_is_named(wf):
    runners = re.findall(r"^\s*runs-on:\s*(\S+)", wf.read_text(encoding="utf-8"), re.M)
    assert runners, wf.name
    for r in runners:
        assert re.fullmatch(r"ubuntu-\d\d\.\d\d", r), f"{wf.name}: runs-on {r}, not an explicit image"


@pytest.mark.parametrize("wf", WORKFLOWS, ids=lambda p: p.name)
def test_no_action_runs_on_a_deprecated_node(wf):
    for action, major in re.findall(r"uses:\s*(actions/[\w-]+)@v(\d+)", wf.read_text(encoding="utf-8")):
        floor = NODE24_FROM.get(action)
        assert floor is not None, f"{wf.name}: {action} has no known Node.js 24 major here"
        assert int(major) >= floor, f"{wf.name}: {action}@v{major} targets a deprecated Node.js"
