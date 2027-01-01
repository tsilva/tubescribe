import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path

from tubescribe.archive import inspect_srt, save
from tubescribe.cli import main
from tubescribe.dashboard import Handler, revision, route
from tubescribe.library import reader

CID = "UC" + "a" * 22
VID = "ABCDEFGHIJK"
CAPTION = b"1\r\n00:00:00,000 --> 00:00:02,000\r\nSearchable <script> example\r\n"
ISSUE = f"# Latest issue\n\n## Testing\n\n[Clip](https://www.youtube.com/watch?v={VID}&t=1s)\n\n## Source index\n\n- [Item](https://www.youtube.com/watch?v={VID})\n"


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.base = Path(tmp.name)
        self.library = self.base / "library"
        self.source = self.base / "source"
        local = self.source / ".local"
        save(self.source / "channels.json", {CID: "A & B"})
        save(
            local / "catalog.json",
            {
                VID: dict(
                    id=VID,
                    channel_id=CID,
                    title="<Title>",
                    published="2025-01-02T00:00:00+00:00",
                    **inspect_srt(CAPTION),
                )
            },
        )
        save(local / "pending.json", [])
        save(local / "last-crawl.json", {})
        (local / "briefings").mkdir()
        (local / "briefings/2025-01-02.md").write_text(ISSUE)
        (local / "transcripts").mkdir()
        (local / "transcripts" / (VID + ".srt")).write_bytes(CAPTION)

    def cli(self, *args, code=0):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["--library", str(self.library), *map(str, args)]), code)
        return out.getvalue()

    def test_empty_reader_never_initializes_library(self):
        with closing(reader(self.library)) as db:
            self.assertIn(b"No briefings", route(db, "/")[1])
            self.assertIn(b"0 videos", route(db, "/library")[1])
        self.assertFalse(self.library.exists())

    def test_migration_search_and_no_writes(self):
        self.cli("migrate", self.source)
        dest = self.library / "transcripts" / (VID + ".srt")
        mtime = dest.stat().st_mtime_ns
        self.cli("migrate", self.source)
        self.assertEqual(mtime, dest.stat().st_mtime_ns)
        self.assertEqual(self.cli("sources"), "")
        self.cli("check")
        with closing(reader(self.library)) as db:
            for path, text in [
                ("/", "Latest issue"),
                ("/topics", "Testing"),
                ("/channels", "A &amp; B"),
                ("/library?q=SEARCHABLE", "&lt;Title&gt;"),
                ("/library?q=none", "0 videos"),
                ("/video/" + VID, "&lt;script&gt;"),
            ]:
                self.assertIn(text.encode(), route(db, path)[1])
            self.assertEqual(route(db, "/video/" + VID + ".srt")[1], CAPTION)
            self.assertEqual(route(db, "/issue/2025-01-02.md")[1], ISSUE.encode())
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM videos")
        dest.write_bytes(b"edited")
        self.cli("check", code=2)
        with self.assertRaises(ValueError):
            self.cli("migrate", self.source)
        self.assertEqual(dest.read_bytes(), b"edited")

    def test_local_import_only_new_ids(self):
        self.cli("migrate", self.source)
        from tubescribe.library import read

        catalog = read(self.library / "catalog.json")
        other = "0123456789A"
        catalog[other] = dict(
            id=other, channel_id=CID, title="new", published="2025-01-03T00:00:00+00:00"
        )
        save(self.library / "catalog.json", catalog)
        save(self.library / "collection.json", {"downloads": str(self.base)})
        (self.base / f"New - {other}.srt").write_bytes(CAPTION)
        self.assertIn("1 added", self.cli("import", "--downloads", self.base))
        self.assertIn("0 added", self.cli("import", "--downloads", self.base))
        self.assertIn(other, self.cli("sources"))
        self.assertNotIn(VID, self.cli("sources"))
        self.cli("check")

    def test_revision_tracks_indexing_without_creating_data(self):
        original = revision(self.library)
        self.assertFalse(self.library.exists())
        self.cli("migrate", self.source)
        indexed = revision(self.library)
        self.assertNotEqual(indexed, original)
        self.assertEqual(indexed, revision(self.library))

    def test_http_boundaries(self):
        self.cli("migrate", self.source)
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.root = self.library
            thread = threading.Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                for method, path, status, headers in [
                    ("GET", "/", 200, {}),
                    ("HEAD", "/", 200, {}),
                    ("GET", "/revision", 200, {}),
                    ("GET", "/refresh.js", 200, {}),
                    ("GET", "/revision", 403, {"Sec-Fetch-Site": "cross-site"}),
                    ("GET", "/../channels.json", 404, {}),
                    ("GET", "/reader.sqlite3", 404, {}),
                    ("GET", "/api/snapshot", 404, {}),
                    ("GET", "/", 403, {"Host": "remote.example"}),
                    ("GET", "/", 403, {"Sec-Fetch-Site": "cross-site"}),
                    *((m, "/", 405, {}) for m in ("POST", "PUT", "PATCH", "DELETE")),
                ]:
                    with closing(
                        HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    ) as http:
                        http.request(method, path, headers=headers)
                        result = http.getresponse()
                        self.assertEqual(result.status, status)
                        if status == 200 and method == "GET":
                            self.assertEqual(result.getheader("Cache-Control"), "no-store")
                            self.assertIn(
                                "script-src 'self'", result.getheader("Content-Security-Policy")
                            )
                            body = result.read()
                            if path == "/":
                                self.assertIn(b'src="/refresh.js"', body)
                                self.assertIn(revision(self.library).encode(), body)
                            if path == "/revision":
                                self.assertEqual(body, revision(self.library).encode())
                        if method == "HEAD":
                            self.assertEqual(result.read(), b"")
            finally:
                server.shutdown()
                thread.join()
