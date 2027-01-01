---
name: tubescribe_verify-pipeline
description: Check the local TubeScribe library, Subtube archive, briefing links and read-only reader. Use for local migration checks, smoke tests and selected video verification.
---

# Verify the local library

Use the repository root and selected library in AGENTS.md. Default to read-only checks. Never start discovery, open YouTube watch pages, replace files or rebuild the index merely to verify it.

1. Run `scripts/verify` for the synthetic offline tests. Run `scripts/tubescribe check` for the actual library. Report missing or modified captions, mismatched source indexes, outstanding jobs and stale reader data separately. Inspect last-crawl.json for partial feed coverage.
2. For selected videos, compare the SQLite entry to the corresponding transcript, including timing and hash. Distinguish older imported material from Subtube captures. A video can have captions without a saved summary.
3. For an interface check, use a verified running loopback URL or start the local reader using the command in AGENTS.md. Verify the requested issue, topics, channel filter, transcript search, local subtitle download and timestamp links. Check timestamps without following external links. Respect the user's browser policy. Close only task-owned tabs and stop disposable servers.
4. Report exactly what was tested, coverage and unresolved warnings. Keep private details out of tracked files. A clean local archive does not prove complete feed discovery.
