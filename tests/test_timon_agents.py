"""Installs both agents with stand-ins for ssh, timon and pip, because none of them is here."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def machine(tmp_path):
    """Returns a function that runs timon/install.sh and gives its output and Timon's log."""
    repo, home, stubs = (tmp_path / n for n in ("repo", "home", "bin"))
    for folder in (home, stubs):
        folder.mkdir()
    for part in ("timon", "crudehouse"):
        shutil.copytree(ROOT / part, repo / part)
    shutil.copy(ROOT / "pyproject.toml", repo)
    prices = tmp_path / "prices"
    setup = repo / "timon" / "paper-trader" / "setup.sh"
    setup.write_text(setup.read_text().replace("/var/lib/crudehouse", str(prices)))
    log, made = tmp_path / "log", tmp_path / "made"
    made.touch()
    fake = {
        "ssh": f'cd {home} && HOME={home} exec bash -c "$2"',
        "python3": 'mkdir -p "$3/bin"; ln -sf /bin/true "$3/bin/pip"',
        "timon": f"""echo "$@" >>{log}
case "$1 $2" in
  "list "|"trigger list") cat {made} ;;
  "agent create") echo "\\"$3\\"" >>{made} ;;
  "trigger create") echo '"name": "Paper Trader daily review"' >>{made} ;;
esac""",
    }
    for name, body in fake.items():
        (stubs / name).write_text("#!/bin/bash\n" + body + "\n")
        (stubs / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"}

    def install(*args):
        log.write_text("")
        done = subprocess.run(
            [str(repo / "timon" / "install.sh"), *args], env=env, capture_output=True, text=True
        )
        return done, log.read_text()

    install.home, install.prices = home, prices
    return install


def with_prices(machine):
    machine.prices.mkdir()
    (machine.prices / "prices.db").touch()


def test_both_agents_share_one_desk_and_one_review(machine):
    with_prices(machine)
    done, log = machine()
    assert done.returncode == 0, done.stderr
    assert "Created Paper Trader" in done.stdout and "Created Strategy Scout" in done.stdout
    shared = machine.home / "crude-desk" / "shared"
    for agent in ("paper-trader", "strategy-scout"):
        assert (machine.home / agent / "shared").resolve() == shared
        assert (machine.home / agent / "desk").resolve() == machine.home / "crude-desk" / "desk"
        assert f"agent extra-dirs add {agent} {shared} --write" in log
        assert not (machine.home / agent / "crudehouse").exists()  # the program is out of reach
    assert (machine.home / "crude-desk" / "src" / "crudehouse" / "desk.py").is_file()
    assert log.count("trigger create") == 1
    assert "--cron 20 9 * * 1-5 --tz Asia/Kolkata --task-agent paper-trader" in log


def test_an_update_keeps_rules_lessons_and_schedule(machine):
    with_prices(machine)
    machine()
    shared = machine.home / "crude-desk" / "shared"
    (shared / "LESSONS.md").write_text("mine")
    (shared / "rules" / "a.json").write_text("{}")
    done, log = machine()
    assert "Updated Paper Trader" in done.stdout and "Updated Strategy Scout" in done.stdout
    assert "trigger create" not in log and "agent create" not in log
    assert (shared / "LESSONS.md").read_text() == "mine"
    assert (shared / "rules" / "a.json").read_text() == "{}"


def test_the_trader_needs_prices_and_the_scout_works_alone(machine):
    done, log = machine()
    assert done.returncode and "Run ./deploy/install.sh first" in done.stdout
    assert "create" not in log
    done, log = machine("strategy-scout")
    assert done.returncode == 0 and "Created Strategy Scout" in done.stdout
    assert "extra-dirs" not in log


def test_an_unknown_agent_is_refused(machine):
    done, _ = machine("../crudehouse")
    assert done.returncode and "Usage" in done.stdout
