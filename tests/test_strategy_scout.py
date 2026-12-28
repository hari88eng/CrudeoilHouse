from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

SCOUT = Path(__file__).parent.parent / "timon" / "strategy-scout"
spec = importlib.util.spec_from_file_location("transcript", SCOUT / "transcript.py")
transcript = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transcript)


def track(url):
    return [{"ext": "vtt", "url": "no"}, {"ext": "json3", "url": url}]


def test_captions_written_by_a_person_win_then_the_spoken_language():
    machine = {"en": track("translated"), "hi-orig": track("spoken")}
    info = {"language": "hi", "subtitles": {}, "automatic_captions": machine}
    assert transcript.pick(info) == ("hi-orig", "machine-made", "spoken")
    info["subtitles"] = {"live_chat": track("chat"), "en": track("typed")}
    assert transcript.pick(info) == ("en", "written by a person", "typed")
    assert transcript.pick({"id": "x"}) is None


def test_transcript_has_times_and_source(tmp_path):
    events = [
        {"tStartMs": 0, "segs": [{"utf8": "Buy above"}, {"utf8": " the high"}]},
        {"tStartMs": 5000, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 9000, "segs": [{"utf8": "of the day."}]},
        {"tStartMs": 3725000, "segs": [{"utf8": "Thanks."}]},
        {"tStartMs": 3726000},
    ]
    info = {"id": "a-b_1/../x", "title": "ORB", "channel": "C", "upload_date": "20260101"}
    path = transcript.save(info, {"events": events}, "en", "machine-made", tmp_path / "t")
    assert path.parent == tmp_path / "t"
    body = path.read_text()
    assert "[0:00] Buy above the high of the day.\n\n[1:02:05] Thanks." in body
    assert "machine-made" in body


def test_setup_creates_then_updates_and_keeps_the_library(tmp_path):
    """With stand-ins for timon and pip, because neither is here."""
    scout, stubs = tmp_path / "scout", tmp_path / "bin"
    scout.mkdir()
    stubs.mkdir()
    for name in ("setup.sh", "prompt.md"):
        (scout / name).write_bytes((SCOUT / name).read_bytes())
    (scout / ".venv" / "bin").mkdir(parents=True)
    log, made = tmp_path / "log", tmp_path / "made"
    fake = {
        stubs / "timon": f'echo "$@" >>{log}\n'
        f'[ "$1" = list ] && {{ [ -f {made} ] && echo \'"strategy-scout"\'; exit 0; }}\n'
        f"touch {made}",
        scout / ".venv" / "bin" / "pip": "exit 0",
    }
    for path, body in fake.items():
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)
    env = {"PATH": f"{stubs}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    run = ["bash", str(scout / "setup.sh")]
    assert "Created" in subprocess.run(run, env=env, capture_output=True, text=True).stdout
    (scout / "library" / "INDEX.md").write_text("mine")
    assert "Updated" in subprocess.run(run, env=env, capture_output=True, text=True).stdout
    assert (scout / "library" / "INDEX.md").read_text() == "mine"
    commands = log.read_text()
    assert "agent create strategy-scout --backend claude --display-name Strategy Scout" in commands
    assert "agent update strategy-scout" in commands and f"--cwd {scout}" in commands
