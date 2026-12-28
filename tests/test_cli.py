"""Runs the real command line, the way the services do."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def crudehouse(tmp_path, *args):
    code = "from crudehouse.cli import main; main()"
    env = {
        "CRUDEHOUSE_DB": str(tmp_path / "market.db"),
        "CRUDEHOUSE_SHARE": str(tmp_path / "prices.db"),
        "PYTHONPATH": str(ROOT),
    }
    return subprocess.run(
        [sys.executable, "-c", code, *args], cwd=tmp_path, env=env, capture_output=True, text=True
    )


@pytest.mark.parametrize("command", ["status", "trades", "replay", "compare", "research", "share"])
def test_offline_commands_run_on_an_empty_database(tmp_path, command):
    done = crudehouse(tmp_path, command)
    assert done.returncode == 0, done.stderr


def test_every_service_starts_a_command_that_exists(tmp_path):
    offered = crudehouse(tmp_path, "--help").stdout
    started = [
        re.search(r"bin/crudehouse (\w+)", f.read_text()) for f in ROOT.glob("deploy/*.service.in")
    ]
    names = {m[1] for m in started if m}
    assert names == {"record", "dashboard", "research", "share"}
    assert all(name in offered for name in names)
