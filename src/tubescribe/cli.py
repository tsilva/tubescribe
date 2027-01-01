"""Manage a private library or start the read-only reader."""

import argparse
import fcntl
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .archive import CHANNEL, DOWNLOADS, discover, save, sync, unbriefed
from .library import check, index, legacy, migrate, read, verified

REPO = Path(__file__).resolve().parents[2]
DEFAULT = (
    REPO / ".local" / "library"
    if (REPO / "scripts/tubescribe").exists()
    else Path.home() / ".local/share/tubescribe"
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=os.getenv("TUBESCRIBE_HOME", DEFAULT))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("migrate", "history"):
        commands.add_parser(name).add_argument("source", type=Path)
    for name in ("status", "sources", "index", "check"):
        commands.add_parser(name)
    for name in ("crawl", "import"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--downloads", type=Path, default=os.getenv("SUBTUBE_DOWNLOADS"))
        if name == "crawl":
            cmd.add_argument("--days", type=int, default=7)
    cmd = commands.add_parser("channels")
    cmd.add_argument("id", nargs="?")
    cmd.add_argument("name", nargs="?")
    cmd = commands.add_parser("dashboard")
    cmd.add_argument("action", choices=["serve"])
    cmd.add_argument("--port", default="auto")
    cmd.add_argument("--launchd", action="store_true", help="Use the macOS login agent socket")
    args = parser.parse_args(argv)
    root = args.library.expanduser().resolve()
    if root.is_relative_to(REPO) and not root.is_relative_to(REPO / ".local"):
        parser.error("Choose a private location under .local/ or outside the checkout")
    if args.command == "check":
        return check(root)
    if args.command == "dashboard":
        from .dashboard import serve

        port = 0 if args.port == "auto" else int(args.port)
        if args.launchd and not 1 <= port <= 65535:
            parser.error("--launchd requires a fixed port between 1 and 65535")
        return serve(root, port, launchd=args.launchd)
    if getattr(args, "days", 7) <= 0:
        parser.error("Expected positive --days")
    os.umask(0o077)
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (root / "archive.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Another import is in progress")
        return run(root, args)


def run(root, args):
    action = args.command
    if action == "migrate":
        migrate(args.source.expanduser(), root)
    config = root / "channels.json"
    channels = read(config, {})
    if action == "channels":
        if args.id or args.name:
            if not args.name or not CHANNEL.fullmatch(args.id):
                raise ValueError("Provide channel ID and name")
            channels[args.id] = args.name
            save(config, channels)
        else:
            for cid, name in channels.items():
                print(cid, name)
            return
    if not all(
        CHANNEL.fullmatch(cid) and isinstance(n, str) and n.strip() for cid, n in channels.items()
    ):
        raise ValueError("Check channels.json")
    catalog = read(root / "catalog.json", {})
    notes = []
    if action == "crawl":
        if not channels:
            raise ValueError("Add a channel first")
        end = datetime.now(UTC)
        previous = read(root / "last-crawl.json", {})
        start = end - timedelta(days=args.days)
        if previous:
            start = min(start, datetime.fromisoformat(previous["end"]))
        seen, shorts, notes = discover(channels, catalog, start.isoformat(), end.isoformat())
        print(f"{len(channels)} feeds, {seen} eligible videos, {shorts} Shorts excluded")
    if action in ("crawl", "import"):
        settings = read(root / "collection.json", {})
        downloads = args.downloads or Path(settings.get("downloads", DOWNLOADS))
        added, pending, problems = sync(root, downloads.expanduser(), catalog, channels)
        if action == "crawl":
            save(
                root / "last-crawl.json",
                dict(start=start.isoformat(), end=end.isoformat(), notes=notes),
            )
        print(f"{len(added)} added, {len(pending)} pending")
        notes += problems
    if action == "history":
        legacy(args.source.expanduser(), root, catalog, channels)
        save(root / "catalog.json", catalog)
    valid = verified(root, catalog)
    new = unbriefed(root, valid)
    if action == "sources":
        if new:
            print("## Source index\n")
        for row in sorted(new, key=lambda x: (x["channel_id"], x["published"])):
            title = " ".join(row["title"].split())
            title = re.sub(r"([\\\\`*_[\]<>])", r"\\\1", title)
            print(
                f"- {row['published'][:10]} · {channels.get(row['channel_id'], 'Unknown')} · "
                f"[{title}](https://www.youtube.com/watch?v={row['id']})"
            )
    else:
        if action != "status":
            index(root, channels, valid)
        print(
            f"{len(channels)} channels, {len(valid)}/{len(catalog)} verified, "
            f"{len(new)} unbriefed, {len(list((root / 'briefings').glob('*.md')))} issues"
        )
    for vid in catalog.keys() - valid.keys():
        print(f"{vid}: missing or changed", file=sys.stderr)
    for note in notes:
        print("Review:", note, file=sys.stderr)
    return 2 if notes or len(valid) != len(catalog) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit(str(exc))
