# Local reader and archive

TubeScribe uses Python 3.11 through 3.13 on macOS or Linux. The CLI and reader need only the standard library. Run the examples from the checkout. The optional npm launcher calls the same Python server.

## Choose a private library

A clone starts empty. The default `.local/library/` is ignored by Git. Set `TUBESCRIBE_HOME` to an absolute, private directory to keep the library outside the checkout. Use the same setting for the reader, CLI and agent. A command can override it with `scripts/tubescribe --library PATH ...`. Inside the repository only locations under `.local/` are accepted.

Keep the whole library together. It contains channels.json, catalog.json, pending.json, last-crawl.json, transcripts/, optional summaries/, briefings/ and the generated reader.sqlite3. Back it up separately while no import or briefing write is in progress. The SQLite index contains private text and caption data. Rebuild it with `scripts/tubescribe index` after restoring the source files.

## Collect missing captions

Install [Subtube](https://github.com/tsilva/subtube) in Brave and enable automatic SRT saving. Set `SUBTUBE_DOWNLOADS` to the directory that receives the files, or pass `--downloads PATH` to crawl and import. The default is the Subtube subfolder of Downloads/brave. An optional private collection.json may specify an absolute `downloads` path and a `youtube_account` label for the agent to verify in the browser. The command argument takes precedence over the environment variable, then the private setting. Never store credentials there.

1. Run `scripts/tubescribe channels CHANNEL_ID "Display name"` for each public channel. Use the 24-character ID beginning with UC. Run `scripts/tubescribe channels` to list them.
2. Run `scripts/tubescribe crawl`. It reads public YouTube feeds, filters URLs marked as Shorts and imports matching Subtube SRTs. The default lookback is seven days. Use `--days 14` for a longer initial window. Long gaps extend the window back to the last run, subject to feed limits.
3. Review last-crawl.json. A feed filled with Shorts can hide older videos. TubeScribe checks the separate uploads feed when the mixed feed fills inside the window. Check the channel's Live tab for older streams if prompted. Unlisted, removed or truncated entries can be absent.
4. You or the local agent open only the watch URLs in pending.json in Brave. Subtube saves files named `Title - VIDEO_ID.srt`. The reader never drives the browser. Leave unavailable captions pending and stop on rate limits.
5. Run `scripts/tubescribe import` after the downloads finish. It works offline. Matching uses the video ID, including downloads with numeric suffixes. Unknown downloads are ignored. Existing captions are hashed and never overwritten. The queue retains missing captions beyond the discovery window.

Run `scripts/tubescribe status` for counts or `scripts/tubescribe check` to compare files, source links, citation times and SQLite content. Exit code 2 means review the diagnostic, including incomplete feeds or changed files. Restore changed files from a known good backup before reindexing. A complete local archive does not guarantee a complete YouTube feed.

## Write an edition

Ask the repository's [newsletter skill](../.agents/skills/tubescribe_newsletter/SKILL.md) to prepare the next briefing, or write one yourself. The reader calls no AI service. An agent may process the text using its own configured provider.

`scripts/tubescribe sources` lists verified, previously uncovered videos. Read their SRT files. Save each finished issue in briefings/ as YYYY-MM-DD.md or YYYY-MM-DD-2.md. Use a single level-one title, a short introduction and level-two topic headings. Reusing the same heading groups stories across issues. Use simple paragraphs, emphasis, bullet lists and YouTube links. Raw HTML is escaped. For example, a citation can use `[Source · 0:30](https://www.youtube.com/watch?v=VIDEO_ID&t=30s)`.

Append the generated `## Source index` with only the videos reviewed. These untimed links open the local transcripts and mark the IDs as covered. Drafts belong outside briefings/. Optional one-video summaries go in summaries/VIDEO_ID.md. Run `scripts/tubescribe index` and `scripts/tubescribe check` before reading the new edition.

## Read and search

Run `scripts/tubescribe dashboard serve --port auto` or `npm run dev -- --port auto`. Open the printed address. The reader serves GET and HEAD on IPv4 loopback, uses read-only SQLite access and has no authentication. Other local users may reach the port. Do not expose it through a proxy or tunnel. Pages load local assets only. Following an external timestamp opens YouTube and can trigger Subtube there. Stop the foreground server with Ctrl+C.

Briefings opens the latest issue. Topics links to sections across issues. Library searches titles, channels, summaries and transcript text. Channels filters the library. Each video page offers the original SRT and links to the corresponding times on YouTube. Visible pages check for new indexed material and local asset edits every 2.5 seconds. Checks pause in hidden tabs and while a search field has focus. Save a briefing and run `scripts/tubescribe index` to make it visible.

### Start at login on macOS

From a permanent checkout, run these commands as the signed-in user.

```sh
python3 scripts/install_dashboard_agent.py
python3 scripts/install_dashboard_agent.py --check
```

Bookmark [TubeScribe](http://127.0.0.1:5182/). The per-user LaunchAgent reserves that IPv4 loopback port at login. Opening the bookmark or running `--check` wakes the reader. It exits after 30 seconds without requests and finishes any active responses. The next request after a Python edit loads fresh code. Collection and indexing remain separate operations.

The installer records the current interpreter, checkout and library paths. It refuses to overwrite a different configuration. To remove or relocate the service, run `launchctl bootout "gui/$(id -u)/eu.tsilva.tubescribe.dashboard"` and remove only the matching `~/Library/LaunchAgents/eu.tsilva.tubescribe.dashboard.plist`. Rerun the installer from the new location if needed. Logs are in `~/Library/Logs/eu.tsilva.tubescribe.dashboard.log`.

## Import existing archives

- `scripts/tubescribe migrate PATH` accepts a briefing checkout with channels.json and a .local/ catalog, pending queue, last crawl, transcripts and dated issues. Start with an empty target library. Different existing files stop the copy. Source files stay intact.
- `scripts/tubescribe history PATH` reads an older TubeScribe data directory containing archive.sqlite3 and its companion files. Register the channels first. It copies one completed transcript per known non-Short video, preferring a saved summary and then the newest profile. Historical items stay out of the next briefing. Duplicate profiles, media, older jobs and other reports remain in the original archive. Preserve it for recovery.

Run `scripts/verify` to exercise the importer and reader with temporary synthetic data. CI runs tests, lint and security checks. There is no deployment step.
