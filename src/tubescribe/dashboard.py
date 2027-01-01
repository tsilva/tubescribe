"""Loopback-only GET/HEAD reader. Every request sees a read-only SQLite snapshot."""

import hashlib
import re
import select
from contextlib import closing
from datetime import date
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from .archive import cues
from .library import LINK, reader

ASSETS = Path(__file__).with_name("dashboard_assets")
STATIC = {
    "/refresh.js": ("refresh.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/logo.png": ("brand/header-96.png", "image/png"),
}
WATCH = "https://www.youtube.com/watch?v="
NAV = [
    ("/", "Briefings"),
    ("/topics", "Topics"),
    ("/library", "Library"),
    ("/channels", "Channels"),
]
JOIN = " FROM videos v LEFT JOIN channels c ON v.channel=c.id "
FIELDS = "v.id,v.channel,v.title,v.published,v.duration,c.name,v.summary!='' AS summarized"


def quantity(n, noun):
    return f"{n} {noun}" + ("" if n == 1 else "s")


def day(stamp):
    return date.fromisoformat(stamp[:10]).strftime("%d %b %Y").lstrip("0")


def timecode(seconds):
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return (f"{h}:{m:02}" if h else str(m)) + f":{s:02}"


def page(active, title, body):
    nav = "".join(
        f'<a href="{href}" class="{"active" if active == label else ""}">{label}</a>'
        for href, label in NAV
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" href="/logo.png"><link rel="stylesheet" href="/style.css">
    <title>{esc(title)} · TubeScribe</title></head><body>
    <header><div class="bar"><a class="brand" href="/"><img src="/logo.png" width="38" height="38" alt="">TubeScribe</a>
    <nav>{nav}</nav><span class="local"><i></i>Local library</span></div></header>
    <main>{body}</main></body></html>"""


# Escape all text and recognize only the small markup subset used by local editions.
TOKEN = re.compile(
    r"\[([^\]\n]+)\]\(https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})(?:&t=(\d{1,8})s?)?\)|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*"
)


def inline(text):
    parts = []
    pos = 0
    for m in TOKEN.finditer(text):
        parts.append(esc(text[pos : m.start()]))
        label, vid, t, strong, em = m.groups()
        if vid:
            url = WATCH + vid + "&amp;t=" + t + "s" if t else "/video/" + vid
            parts.append(f'<a href="{url}">{esc(label)}</a>')
        elif strong:
            parts.append(f"<strong>{esc(strong)}</strong>")
        else:
            parts.append(f"<em>{esc(em)}</em>")
        pos = m.end()
    return "".join(parts) + esc(text[pos:])


def sections(body):
    body, _, sources = body.partition("\n## Source index\n")
    story = re.split(r"^# .+$", body, maxsplit=1, flags=re.M)[-1]
    items = re.split(r"^## (.+)$", story, flags=re.M)
    return (
        items[0],
        [(re.sub(r"^\d+\s*/\s*", "", t), p) for t, p in zip(items[1::2], items[2::2], strict=True)],
        sources,
    )


def prose(body):
    parts = []
    for block in re.split(r"\n\s*\n", body.strip()):
        block = block.strip()
        if not block:
            continue
        if block == "---":
            parts.append("<hr>")
        elif block.startswith("#"):
            parts.append("<h3>" + inline(block.lstrip("# ")) + "</h3>")
        elif block.startswith("- "):
            parts.append(
                "<ul>"
                + "".join("<li>" + inline(i) + "</li>" for i in block[2:].split("\n- "))
                + "</ul>"
            )
        else:
            parts.append("<p>" + inline(block) + "</p>")
    return "".join(parts)


def empty(text):
    return '<div class="empty">' + esc(text) + "</div>"


def issues(db):
    return db.execute(
        "SELECT * FROM issues ORDER BY substr(id,1,10) DESC,CAST(substr(id,12) AS INTEGER) DESC"
    ).fetchall()


def edition(db, key):
    all_issues = issues(db)
    if not all_issues and not key:
        return page(
            "Briefings",
            "Briefings",
            "<h1>Briefings</h1>"
            + empty("No briefings yet. New editions will appear here.")
            + '<a href="/library">Explore the library ↗</a>',
        )
    issue = next((x for x in all_issues if x["id"] == key), None) if key else all_issues[0]
    if not issue:
        return None
    intro, stories, sources = sections(issue["body"])
    ids = set(LINK.findall(sources))
    metadata = list(db.execute("SELECT id,channel,duration FROM videos"))
    matched = [v for v in metadata if v["id"] in ids]
    minutes = sum(v["duration"] for v in matched) // 60
    total = len(matched)
    n = len(all_issues) - all_issues.index(issue)
    hero = f'<div class="eyebrow">Edition {n:03} <span> / </span> {day(issue["id"])}</div><h1>{esc(issue["title"])}</h1>'
    top, sep, rest = intro.strip().partition("\n\n")
    if top.startswith("*") and top.endswith("*") and not top.startswith("**") and "·" in top:
        intro = rest
    stats = (
        f'<div class="facts">{quantity(total, "video")} <b>·</b> {quantity(len({x["channel"] for x in matched}), "channel")} <b>·</b> {minutes // 60}h {minutes % 60:02}m of captions</div>'
        if total
        else ""
    )
    copy = '<div class="intro">' + prose(intro) + "</div>"
    toc = ""
    for j, (heading, body) in enumerate(stories, 1):
        toc += f'<a href="#story-{j}"><small>{j:02}</small>{esc(heading)}</a>'
        copy += f'<section id="story-{j}"><div class="number">{j:02}</div><h2>{esc(heading)}</h2>{prose(body)}</section>'
    if sources:
        toc += '<a href="#sources"><small>↳</small>Source index</a>'
        copy += f'<details id="sources"><summary>Source index ({len(ids)})</summary>{prose(sources)}</details>'
    archive = "".join(
        f'<a href="/issue/{x["id"]}">{day(x["id"])} · {esc(x["title"])}</a>'
        for x in all_issues
        if x["id"] != issue["id"]
    )
    archive = '<div class="label">Other editions</div>' + archive if archive else ""
    aside = f'<aside><div class="label">In this issue</div>{toc}{archive}<a class="download" href="/issue/{issue["id"]}.md">Download Markdown ↓</a></aside>'
    return page(
        "Briefings",
        issue["title"],
        f'<div class="layout"><article>{hero}{stats}{copy}</article>{aside}</div>',
    )


def topics(db):
    groups = {}
    for issue in issues(db):
        for j, (title, story) in enumerate(sections(issue["body"])[1], 1):
            excerpt = TOKEN.sub(lambda m: m[1] or m[4] or m[5], story.strip().split("\n")[0])
            groups.setdefault(title, []).append(
                f'<a class="story" href="/issue/{issue["id"]}#story-{j}"><small>{day(issue["id"])}</small><p>{esc(excerpt[:170])}…</p></a>'
            )
    cards = "".join(
        f'<section class="card"><h2>{esc(k)}</h2>{"".join(v)}</section>' for k, v in groups.items()
    )
    return page(
        "Topics",
        "Topics",
        '<h1>Topics</h1><div class="grid">' + (cards or empty("No topics yet.")) + "</div>",
    )


def channels(db):
    cards = ""
    for cid, name, count, recent in db.execute("""SELECT c.id,c.name,count(v.id),max(v.published)
      FROM channels c LEFT JOIN videos v ON v.channel=c.id GROUP BY c.id ORDER BY c.name COLLATE NOCASE"""):
        last = day(recent) if recent else "No videos yet"
        cards += f'<a class="card" href="/library?channel={cid}"><small>{quantity(count, "transcript")}</small><h2>{esc(name)}</h2>{last} ↗</a>'
    return page(
        "Channels",
        "Channels",
        '<h1>Channels</h1><div class="grid">' + (cards or empty("No channels yet.")) + "</div>",
    )


def library(db, params):
    q = params.get("q", [""])[0].strip()[:200]
    channel = params.get("channel", [""])[0]
    options = '<option value="">All channels</option>'
    for cid, name in db.execute("SELECT id,name FROM channels ORDER BY name COLLATE NOCASE"):
        options += (
            f'<option value="{cid}" {"selected" if cid == channel else ""}>{esc(name)}</option>'
        )
    form = f"""<form action="/library" method="get"><input type="search" aria-label="Search" name="q" value="{esc(q)}" placeholder="Search videos and transcripts">
    <select name="channel" aria-label="Channel">{options}</select><button>Search</button></form>"""
    db.create_function("fold", 1, lambda s: (s or "").casefold())
    where = " WHERE (?='' OR v.channel=?) AND (?='' OR instr(fold(v.title||' '||coalesce(c.name,'')||' '||v.transcript||' '||v.summary),?))"
    args = (channel, channel, q, q.casefold())
    count = db.execute("SELECT count(*)" + JOIN + where, args).fetchone()[0]
    offset = min(int(params.get("page", ["1"])[0][:6]) - 1, max(0, count - 1) // 50)
    offset = max(0, offset)
    cards = ""
    for x in db.execute(
        "SELECT " + FIELDS + JOIN + where + " ORDER BY published DESC,v.id LIMIT 50 OFFSET ?",
        (*args, offset * 50),
    ):
        tag = " · Summary" if x["summarized"] else ""
        cards += f"""<a class="row" href="/video/{x["id"]}"><div><small>{esc(x["name"] or "Archive")} · {day(x["published"])}{tag}</small>
        <h3>{esc(x["title"])}</h3></div><span>{timecode(x["duration"])} ↗</span></a>"""
    links = ""
    for i, label in [(offset - 1, "← Previous"), (offset + 1, "Next →")]:
        if i >= 0 and i * 50 < count:
            links += (
                '<a href="/library?'
                + esc(urlencode(dict(q=q, channel=channel, page=i + 1)))
                + '">'
                + label
                + "</a> "
            )
    return page(
        "Library",
        "Library",
        f'<h1>Library</h1>{form}<div class="label">{quantity(count, "video")}</div>'
        + (cards or empty("No matching videos."))
        + links,
    )


def video(db, vid):
    x = db.execute("SELECT v.*,c.name" + JOIN + " WHERE v.id=?", (vid,)).fetchone()
    if not x:
        return None
    title = esc(x["title"])
    text = f"""<article class="single"><a href="/library">← Library</a><div class="eyebrow">{esc(x["name"] or "Archive")} / {day(x["published"])}</div>
    <h1>{title}</h1><div class="facts"><a href="{WATCH + vid}">Watch on YouTube ↗</a> · <a href="/video/{vid}.srt">Download SRT ↓</a></div>"""
    if x["summary"]:
        text += "<details><summary>Saved summary</summary>" + prose(x["summary"]) + "</details>"
    text += "<h2>Transcript</h2>"
    for start, _, body in cues(x["srt"]):
        sec = start // 1000
        text += f'<div class="cue"><a href="{WATCH + vid}&amp;t={sec}s">{timecode(sec)}</a><div>{esc(body)}</div></div>'
    return page("Library", x["title"], text + "</article>")


def route(db, target):
    url = urlsplit(target)
    path = url.path
    if path in STATIC:
        name, mime = STATIC[path]
        return mime, (ASSETS / name).read_bytes(), None
    if path == "/":
        html = edition(db, None)
    elif path == "/channels":
        html = channels(db)
    elif path == "/topics":
        html = topics(db)
    elif path == "/library":
        html = library(db, parse_qs(url.query, max_num_fields=10))
    elif m := re.fullmatch(r"/issue/([0-9-]+)(\.md)?", path):
        if m[2]:
            row = db.execute("SELECT body FROM issues WHERE id=?", (m[1],)).fetchone()
            return ("text/markdown", row[0].encode(), m[1] + ".md") if row else None
        html = edition(db, m[1])
    elif m := re.fullmatch(r"/video/([a-zA-Z0-9_-]{11})(\.srt)?", path):
        if m[2]:
            row = db.execute("SELECT srt FROM videos WHERE id=?", (m[1],)).fetchone()
            return ("application/x-subrip", row[0], m[1] + ".srt") if row else None
        html = video(db, m[1])
    else:
        return None
    return ("text/html; charset=utf-8", html.encode(), None) if html else None


def fingerprint(paths):
    digest = hashlib.blake2s(digest_size=16)
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        digest.update(f"{path.name}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns};".encode())
    return digest.hexdigest()


def source_version():
    return fingerprint(sorted(ASSETS.parent.glob("*.py")))


def revision(root):
    # Stay stable across idle exits, including when a hidden tab becomes visible.
    files = [root / "reader.sqlite3", root / "reader.sqlite3-wal"]
    files.extend(ASSETS / name for name, _ in STATIC.values())
    return hashlib.blake2s(f"{START}:{fingerprint(files)}".encode(), digest_size=16).hexdigest()


START = source_version()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or (
            self.headers.get("Sec-Fetch-Site") == "cross-site"
            and self.headers.get("Sec-Fetch-Dest") != "document"
        ):
            return self.send_error(403)
        version = revision(self.server.root)
        try:
            path = urlsplit(self.path).path
            if path == "/revision":
                result = ("text/plain", version.encode(), None)
            elif path in STATIC:
                result = route(None, self.path)
            else:
                with closing(reader(self.server.root)) as db:
                    db.execute("BEGIN")
                    result = route(db, self.path)
        except ValueError:
            return self.send_error(400)
        if not result:
            return self.send_error(404)
        mime, body, name = result
        if mime.startswith("text/html"):
            tag = f'<script src="/refresh.js" data-revision="{version}" defer></script>'
            body = body.replace(b"</head>", tag.encode() + b"</head>", 1)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; connect-src 'self'; script-src 'self'; img-src 'self'; style-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    do_HEAD = do_GET

    def reject(self):
        self.send_error(405)

    do_POST = do_PUT = do_PATCH = do_DELETE = reject


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = False  # Finish active requests before releasing the process.


def serve(root, port, launchd=False):
    address = ("127.0.0.1", port)
    with DashboardServer(address, Handler, bind_and_activate=not launchd) as server:
        server.root = root
        if launchd:
            from .activation import listener

            server.socket.close()
            server.socket = listener(port)
            server.server_name, server.server_port = address
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            while select.select([server], [], [], 30 if launchd else None)[0]:
                # Leave the pending connection queued for a fresh interpreter.
                if launchd and source_version() != START:
                    return
                server.handle_request()
        except KeyboardInterrupt:
            pass
