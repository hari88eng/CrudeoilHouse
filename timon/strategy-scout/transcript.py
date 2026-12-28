"""Save the captions of a YouTube video as text: transcript.py LINK. Nothing else is downloaded."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

PARAGRAPH_S = 30


def pick(info: dict[str, Any]) -> tuple[str, str, str] | None:
    """(language, kind, address) of the best captions: a person's first, then the spoken language."""
    spoken = (info.get("language") or "").split("-")[0]
    written = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    machine = info.get("automatic_captions") or {}
    original = [k for k in machine if k.endswith("-orig")]
    choices = [("written by a person", written, [spoken, "en", "hi", *written])]
    choices.append(("machine-made", machine, [*original, spoken, "en"]))
    for kind, tracks, wanted in choices:
        for want in wanted:
            for name in tracks if want else ():
                if name == want or name.split("-")[0] == want:
                    for f in tracks[name]:
                        if f.get("ext") == "json3" and f.get("url"):
                            return name, kind, f["url"]
    return None


def text(captions: dict[str, Any]) -> str:
    """Captions as paragraphs of about half a minute, each with its time."""
    out: list[str] = []
    start, words = 0, ""
    for event in captions.get("events", []):
        said = "".join(s.get("utf8", "") for s in event.get("segs") or [])
        if not said.strip():
            continue
        at = event.get("tStartMs", 0) // 1000
        if words and at - start >= PARAGRAPH_S:
            out.append(_paragraph(start, words))
            words = ""
        if not words:
            start = at
        words += " " + said
    if words:
        out.append(_paragraph(start, words))
    return "\n\n".join(out)


def _paragraph(start: int, words: str) -> str:
    h, m, s = start // 3600, start // 60 % 60, start % 60
    stamp = f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"
    return f"[{stamp}] {' '.join(words.split())}"


def save(
    info: dict[str, Any], captions: dict[str, Any], language: str, kind: str, to: Path
) -> Path:
    to.mkdir(exist_ok=True)
    video = re.sub(r"[^\w-]", "", info["id"])
    path = to / f"{video}.md"
    path.write_text(
        f"# {info.get('title')}\n\n"
        f"- Channel: {info.get('channel') or info.get('uploader')}\n"
        f"- Published: {info.get('upload_date')}\n"
        f"- Link: https://www.youtube.com/watch?v={video}\n"
        f"- Captions: {language}, {kind}\n\n{text(captions)}\n",
        encoding="utf-8",
    )
    return path


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("Usage: transcript.py LINK")
    link = sys.argv[1]
    if not re.match(r"https://((www|m)\.)?(youtube\.com|youtu\.be)/", link):
        sys.exit("That is not a YouTube link.")
    import yt_dlp

    options = {
        "quiet": True,
        "skip_download": True,
        "noplaylist": True,
        "ignore_no_formats_error": True,
    }
    try:
        with yt_dlp.YoutubeDL(options) as y:
            info = y.extract_info(link, download=False)
            if info.get("_type") == "playlist":
                sys.exit("That is a playlist or channel. Give the link of one video.")
            best = pick(info)
            if best is None:
                sys.exit("This video has no captions.")
            language, kind, address = best
            captions = json.loads(y.urlopen(address).read())
    except (yt_dlp.utils.YoutubeDLError, yt_dlp.networking.exceptions.RequestError) as exc:
        sys.exit(f"YouTube refused or failed: {exc}")
    print(save(info, captions, language, kind, Path(__file__).parent / "transcripts"))


if __name__ == "__main__":
    main()
