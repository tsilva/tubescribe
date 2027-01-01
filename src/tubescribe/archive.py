"""Incremental, local archive for public YouTube feeds and Subtube SRT downloads."""

import hashlib
import json
import os
import re
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

DOWNLOADS = Path.home() / "Downloads" / "brave" / "Subtube"
VIDEO = re.compile(r"[a-zA-Z0-9_-]{11}")
CHANNEL = re.compile(r"UC[a-zA-Z0-9_-]{22}")
STAMP = re.compile(r"(\d{2,}):([0-5]\d):([0-5]\d),(\d{3})")
NAME = re.compile(r".+ - ([a-zA-Z0-9_-]{11})(?: \(\d+\))?\.srt")


def write(path, content, replace=True):
    """Atomic install. Existing raw transcripts are never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def save(path, obj):
    content = (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    if not path.exists() or path.read_bytes() != content:
        write(path, content)


def milliseconds(time):
    match = STAMP.fullmatch(time)
    if not match:
        raise ValueError("invalid timestamp")
    h, m, s, ms = map(int, match.groups())
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def cues(raw):
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").strip()
    last = 0
    for i, block in enumerate(re.split(r"\n\s*\n", text), 1):
        number, span, body = block.split("\n", 2)
        start, end = map(milliseconds, span.split(" --> "))
        # Earlier archives sometimes round adjacent boundaries 1 ms apart.
        if int(number) != i or not body.strip() or start + 1 < last or end <= start:
            raise ValueError(f"invalid cue {i}")
        last = end
        yield start, end, body


def inspect_srt(raw):
    words = 0
    for i, (_, last, body) in enumerate(cues(raw), 1):
        words += len(body.split())
    return dict(cues=i, words=words, end_ms=last, sha256=hashlib.sha256(raw).hexdigest())


def parse_feed(raw, channel):
    rows = []
    for item in ET.fromstring(raw).findall("{*}entry"):
        vid = item.findtext("{*}videoId", "")
        url = item.find("{*}link").get("href", "")
        if not url:
            raise ValueError("missing video link")
        if item.findtext("{*}channelId") != channel or not VIDEO.fullmatch(vid):
            raise ValueError("unrecognized channel or video ID")
        published = datetime.fromisoformat(item.findtext("{*}published").replace("Z", "+00:00"))
        if published.tzinfo is None:
            raise ValueError("missing timezone")
        rows.append(
            dict(
                channel_id=channel,
                id=vid,
                title=item.findtext("{*}title", vid),
                published=published.astimezone(UTC).isoformat(),
                short="/shorts/" in url,
            )
        )
    if not rows:
        raise ValueError("empty feed")
    return rows


def feed(channel, playlist=None):
    query = "playlist_id=" + playlist + channel[2:] if playlist else "channel_id=" + channel
    with urllib.request.urlopen(
        "https://www.youtube.com/feeds/videos.xml?" + query, timeout=15
    ) as response:
        return parse_feed(response.read(), channel)


def discover(channels, catalog, start, end, fetch=feed):
    problems, shorts, seen = [], set(), {}
    for channel, name in channels.items():
        try:
            rows = fetch(channel)
            if min(x["published"] for x in rows) > start and len(rows) >= 15:
                # The mixed feed may be full of Shorts. Check the separate video feed.
                try:
                    extra = fetch(channel, "UULF")
                    if min(x["published"] for x in extra) > start and len(extra) >= 15:
                        problems.append(f"{name}: recent videos may be truncated")
                    rows += extra
                except (OSError, ValueError, ET.ParseError) as exc:
                    problems.append(f"{name}: video feed unavailable ({exc})")
                problems.append(
                    f"{name}: mixed feed ends inside window, check Live tab for older streams"
                )
            for x in rows:
                if not start <= x["published"] <= end:
                    continue
                vid = x["id"]
                if x["short"]:
                    shorts.add(vid)
                    continue
                if vid not in shorts:
                    seen[vid] = {k: v for k, v in x.items() if k != "short"}
        except (OSError, ValueError, AttributeError, ET.ParseError) as exc:
            problems.append(f"{name}: {exc}")
    for vid in shorts:
        seen.pop(vid, None)
    for vid, row in seen.items():
        catalog.setdefault(vid, row)
    return len(seen), len(shorts), problems


def sync(local, downloads, catalog, channels):
    candidates = {}
    if downloads.is_dir():
        for path in sorted(downloads.glob("*.srt")):
            match = NAME.fullmatch(path.name)
            if match and not path.is_symlink():
                candidates.setdefault(match[1], []).append(path)
    added, pending, problems = [], [], []
    for vid, row in catalog.items():
        if not VIDEO.fullmatch(vid) or row["id"] != vid:
            raise ValueError("invalid catalogue ID")
        destination = local / "transcripts" / (vid + ".srt")
        expected = row.get("sha256")
        if destination.is_symlink():
            raise ValueError(f"{vid}: unexpected link in transcript archive")
        if destination.exists():
            raw = destination.read_bytes()
            if expected and hashlib.sha256(raw).hexdigest() != expected:
                problems.append(f"{vid}: archived file changed, inspect before replacing")
                continue
            if not expected:
                row.update(inspect_srt(raw))
            continue
        if row["channel_id"] not in channels:
            continue
        for path in candidates.get(vid, []):
            try:
                raw = path.read_bytes()
                info = inspect_srt(raw)
                if expected and info["sha256"] != expected:
                    raise ValueError("does not match the previous archive copy")
            except (OSError, ValueError) as exc:
                problems.append(f"{vid}: rejected {path.name} ({exc})")
                continue
            write(destination, raw, replace=False)
            row.update(info)
            added.append(vid)
            break
        else:
            pending.append(
                dict(
                    id=vid,
                    channel=channels[row["channel_id"]],
                    title=row["title"],
                    published=row["published"],
                    url="https://www.youtube.com/watch?v=" + vid,
                )
            )
    pending.sort(key=lambda x: x["published"])
    save(local / "catalog.json", catalog)
    save(local / "pending.json", pending)
    return added, pending, problems


def unbriefed(local, valid):
    covered = set()
    for path in (local / "briefings").glob("*.md"):
        index = path.read_text().partition("\n## Source index\n")[2]
        covered.update(
            re.findall(r"\(https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})\)", index)
        )
    return [row for vid, row in valid.items() if vid not in covered and not row.get("historical")]
