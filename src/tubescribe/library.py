"""Private archive imports and rebuildable SQLite reader index."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .archive import CHANNEL, VIDEO, cues, write

ISSUE = re.compile(r"\d{4}-\d{2}-\d{2}(?:-\d+)?")
LINK = re.compile(r"\(https://www\.youtube\.com/watch\?v=([\w-]{11})\)")
SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY, channel TEXT, title TEXT,
 published TEXT, duration INTEGER, transcript TEXT, summary TEXT, srt BLOB, sha TEXT);
CREATE TABLE IF NOT EXISTS issues(id TEXT PRIMARY KEY, title TEXT, body TEXT);
"""


def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def verified(root, catalog):
    valid = {}
    for vid, row in catalog.items():
        if not VIDEO.fullmatch(vid) or row["id"] != vid or not CHANNEL.fullmatch(row["channel_id"]):
            raise ValueError("Invalid archive ID")
        path = root / "transcripts" / (vid + ".srt")
        if (
            path.is_file()
            and not path.is_symlink()
            and hashlib.sha256(path.read_bytes()).hexdigest() == row.get("sha256")
        ):
            valid[vid] = row
    return valid


def migrate(source, root):
    """Import the existing briefing format. Never replace a different local file."""
    local = source / ".local"
    catalog = read(local / "catalog.json")
    files = {Path("channels.json"): source / "channels.json"}
    if not catalog or len(verified(local, catalog)) != len(catalog):
        raise ValueError("Source catalog empty or incomplete")
    for path in (
        [local / name for name in ("catalog.json", "pending.json", "last-crawl.json")]
        + list((local / "transcripts").glob("*.srt"))
        + list((local / "briefings").glob("*.md"))
    ):
        files[path.relative_to(local)] = path
    # Subsequent local crawls can extend the catalog and advance the queue.
    current = read(root / "catalog.json", {})
    if current and all(current.get(k) == v for k, v in catalog.items()):
        for state in ("catalog.json", "pending.json", "last-crawl.json"):
            if (root / state).exists():
                files.pop(Path(state))
    for name, path in files.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or linked input {name}")
        dest = root / name
        if dest.exists() and dest.read_bytes() != path.read_bytes():
            raise ValueError(f"Different library file already exists at {name}")
    for name, path in files.items():
        dest = root / name
        if not dest.exists():
            write(dest, path.read_bytes(), replace=False)
        if dest.read_bytes() != path.read_bytes():
            raise ValueError(f"Verification failed for {name}")
    print(f"{len(files)} source files verified")


def reader(root):
    db = root / "reader.sqlite3"
    if db.is_file():
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(":memory:")
        conn.executescript(SCHEMA)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def index(root, channels, valid):
    issues = []
    for path in sorted((root / "briefings").glob("*.md")):
        if path.is_symlink() or not ISSUE.fullmatch(path.stem):
            raise ValueError("Expected dated Markdown issue")
        body = path.read_text()
        title = re.search(r"^# (.+)$", body, re.M)
        if not title:
            raise ValueError(f"Missing issue title in {path.name}")
        issues.append((path.stem, title[1], body))
    with closing(sqlite3.connect(root / "reader.sqlite3")) as conn, conn:
        conn.executescript(SCHEMA)
        conn.execute("DELETE FROM channels")
        conn.executemany("INSERT INTO channels VALUES (?,?)", channels.items())
        conn.execute("DELETE FROM issues")
        conn.executemany("INSERT INTO issues VALUES (?,?,?)", issues)
        old = dict(conn.execute("SELECT id,sha FROM videos"))
        conn.executemany("DELETE FROM videos WHERE id=?", [(i,) for i in old.keys() - valid.keys()])
        for vid, row in valid.items():
            summary = root / "summaries" / (vid + ".md")
            note = summary.read_text() if summary.is_file() and not summary.is_symlink() else ""
            if old.get(vid) == row["sha256"]:
                conn.execute(
                    "UPDATE videos SET summary=?,title=?,published=?,channel=? WHERE id=?",
                    (note, row["title"], row["published"], row["channel_id"], vid),
                )
                continue
            raw = (root / "transcripts" / (vid + ".srt")).read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("Transcript changed during indexing")
            transcript = " ".join(body for _, _, body in cues(raw))
            conn.execute(
                "INSERT OR REPLACE INTO videos VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    vid,
                    row["channel_id"],
                    row["title"],
                    row["published"],
                    row["end_ms"] // 1000,
                    transcript,
                    note,
                    raw,
                    row["sha256"],
                ),
            )


def legacy(source, root, catalog, channels):
    """Recover previously processed local videos without enqueuing the unprocessed backlog."""
    from .archive import inspect_srt

    def inside(name):
        p = (source / name).resolve()
        if not p.is_relative_to(source.resolve()):
            raise ValueError("External path in old archive")
        return p

    with closing(
        sqlite3.connect((source / "archive.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        entries = conn.execute("""SELECT v.id,v.channel_id,v.title,v.published_at,t.json_path,a.output_dir
          FROM transcripts t JOIN jobs j ON j.id=t.job_id JOIN videos v ON v.id=j.video_id
          LEFT JOIN artifacts a ON a.job_id=j.id AND a.workflow='summary' AND a.state='complete'
          WHERE v.kind != 'short' ORDER BY a.output_dir IS NULL,t.saved_at DESC""")
        for vid, cid, title, stamp, path, folder in entries:
            if cid not in channels or vid in catalog or not VIDEO.fullmatch(vid):
                continue
            raw = inside(Path(path).with_suffix(".srt")).read_bytes()
            info = inspect_srt(raw)
            targets = [(root / "transcripts" / (vid + ".srt"), raw)]
            if folder:
                targets.append(
                    (
                        root / "summaries" / (vid + ".md"),
                        inside(Path(folder) / "artifact.md").read_bytes(),
                    )
                )
            for dest, content in targets:
                if not dest.exists():
                    write(dest, content, replace=False)
                if dest.read_bytes() != content:
                    raise ValueError(f"Conflicting local copy for {vid}")
            catalog[vid] = dict(
                id=vid,
                channel_id=cid,
                title=title,
                historical=True,
                published=datetime.fromtimestamp(int(stamp), UTC).isoformat(),
                **info,
            )


def check(root):
    """Compare the live reader snapshot to its source files, without writing."""
    catalog = read(root / "catalog.json", {})
    channels = read(root / "channels.json", {})
    valid = verified(root, catalog)
    pending = {item["id"] for item in read(root / "pending.json", [])}
    problems = []
    for vid in catalog.keys() - valid.keys():
        problems.append(f"{vid}: missing or changed")
    for vid in pending - (catalog.keys() - valid.keys()):
        problems.append(f"{vid}: stale pending entry")
    with closing(reader(root)) as conn:
        conn.execute("BEGIN")
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            problems.append("SQLite integrity check failed")
        if dict(conn.execute("SELECT id,name FROM channels")) != channels:
            problems.append("Reader channel list differs")
        if {v[0] for v in conn.execute("SELECT id FROM videos")} != valid.keys():
            problems.append("Reader video inventory differs")
        for record in conn.execute("SELECT * FROM videos"):
            vid = record["id"]
            if vid not in valid:
                continue
            summary = root / "summaries" / (vid + ".md")
            expected = summary.read_text() if summary.is_file() and not summary.is_symlink() else ""
            row = valid[vid]
            if (
                hashlib.sha256(record["srt"]).hexdigest() != row["sha256"]
                or record["summary"] != expected
                or record["title"] != row["title"]
                or record["channel"] != row["channel_id"]
                or record["published"] != row["published"]
                or record["transcript"] != " ".join(body for _, _, body in cues(record["srt"]))
            ):
                problems.append(f"{vid}: reader copy differs")
        issues = {
            p.stem: p.read_text() for p in (root / "briefings").glob("*.md") if not p.is_symlink()
        }
        if dict(conn.execute("SELECT id,body FROM issues")) != issues:
            problems.append("Reader issues differ")
        for key, body in issues.items():
            ids = set(LINK.findall(body.partition("\n## Source index\n")[2]))
            if not ids or not ids <= valid.keys():
                problems.append(f"{key}: incomplete source index")
            for vid, t in re.findall(r"watch\?v=([\w-]{11})&t=(\d+)s?", body):
                if vid not in ids or vid not in valid or int(t) * 1000 >= valid[vid]["end_ms"]:
                    problems.append(f"{key}: check {vid} at {t}s")
    print(
        f"{len(channels)} channels, {len(valid)} verified transcripts, {len(issues)} issues, {len(pending)} pending"
    )
    for problem in problems:
        print(problem)
    return 2 if problems else 0
