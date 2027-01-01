import tempfile
import unittest
from pathlib import Path

from tubescribe.archive import discover, parse_feed, sync, unbriefed

CID = "UC" + "a" * 22
VID = "v" * 11
CHANNELS = {CID: "Channel"}
NOW = "2026-01-02T00:00:00+00:00"
SRT = b"1\n00:00:00,000 --> 00:00:01,000\nHello there\n"


def entry(vid=VID, date=NOW, short=False):
    return dict(id=vid, channel_id=CID, title="Example", published=date, short=short)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.downloads = Path(tmp.name)
        self.local = self.downloads / ".local"
        self.original = self.downloads / f"Original - {VID}.srt"
        self.archive = self.local / "transcripts" / (VID + ".srt")
        self.catalog = {VID: entry()}

    def run_sync(self):
        return sync(self.local, self.downloads, self.catalog, CHANNELS)

    def test_only_known_videos_and_never_overwrite(self):
        self.original.write_bytes(SRT)
        (self.downloads / "Other - 0123456789A.srt").write_bytes(SRT)
        self.assertEqual(self.run_sync(), ([VID], [], []))
        stat = self.archive.stat()
        self.original.unlink()
        (self.downloads / f"New title - {VID} (1).srt").write_bytes(SRT + b"extra")
        self.assertEqual(self.run_sync(), ([], [], []))
        self.assertEqual(self.archive.stat().st_ino, stat.st_ino)
        self.assertEqual(self.archive.read_bytes(), SRT)
        self.assertEqual(list(self.archive.parent.iterdir()), [self.archive])

    def test_late_arrival_and_repair(self):
        self.assertEqual(self.run_sync()[1][0]["id"], VID)
        self.original.write_bytes(SRT)
        self.assertEqual(self.run_sync()[0], [VID])
        self.archive.unlink()
        self.assertEqual(self.run_sync()[0], [VID])
        self.archive.write_bytes(b"edited")
        self.assertTrue(self.run_sync()[2])
        self.assertEqual(self.archive.read_bytes(), b"edited")

    def test_invalid_subtitles_stay_pending(self):
        self.original.write_bytes(b"<html>not captions</html>")
        added, pending, problems = self.run_sync()
        self.assertTrue(problems and pending)
        self.assertFalse(added or self.archive.exists())

    def test_short_and_date_filtering(self):
        xml = f"""<feed xmlns="urn:atom" xmlns:yt="urn:youtube"><entry>
          <yt:channelId>{CID}</yt:channelId><yt:videoId>0123456789A</yt:videoId>
          <link href="https://www.youtube.com/shorts/0123456789A"/>
          <published>{NOW}</published></entry></feed>"""
        rows = parse_feed(xml, CID) + [entry(), entry("x" * 11, "2024-01-01")]
        result = {}
        self.assertEqual(discover(CHANNELS, result, NOW, NOW, lambda _: rows), (1, 1, []))
        self.assertEqual(list(result), [VID])

    def test_failed_feed_preserves_old_queue(self):
        def offline(_):
            raise OSError("test outage")

        self.assertTrue(discover(CHANNELS, self.catalog, NOW, NOW, offline)[2])
        self.assertEqual(self.run_sync()[1][0]["id"], VID)

    def test_only_indexed_sources_count(self):
        folder = self.local / "briefings"
        folder.mkdir(parents=True)
        path = folder / "issue.md"
        link = f"[link](https://www.youtube.com/watch?v={VID})"
        path.write_text("# Title\n" + link)
        self.assertEqual(unbriefed(self.local, self.catalog), [self.catalog[VID]])
        path.write_text("# Title\n\n## Source index\n\n" + link)
        self.assertFalse(unbriefed(self.local, self.catalog))
