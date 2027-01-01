<p align="center">
  <img src="logo.png" alt="TubeScribe logo" width="240">
  <br>
  <!-- repo-tagline:start -->
  <strong>📽️ Read YouTube briefings on your computer 📚</strong>
  <!-- repo-tagline:end -->
</p>

<p align="center">
  <a href="https://github.com/tsilva/tubescribe/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/actions/workflow/status/tsilva/tubescribe/ci.yml?branch=main&amp;label=CI" alt="CI workflow status on main" /></a>
  <a href="https://github.com/tsilva/tubescribe/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%E2%80%933.13-blue" alt="Python 3.11–3.13" /></a>
  <a href="https://github.com/tsilva/tubescribe/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue" alt="MIT license" /></a>
</p>

TubeScribe is a local, read-only library for people who follow YouTube channels. Start with the latest briefing, follow a topic across editions or search a transcript and jump to the exact moment on YouTube.

## Get started

On macOS or Linux with Python 3.11–3.13, run this from the checkout.

```sh
scripts/tubescribe dashboard serve --port auto
```

Open the printed loopback address. On macOS you can also [use a permanent bookmark](docs/guide.md#start-at-login-on-macos). A new library starts empty. You can read saved material offline. The private library lives in Git-ignored `.local/library/` by default. Set `TUBESCRIBE_HOME` to choose another location and back it up separately.

## Add your first channel

Enable automatic SRT downloads in [Subtube](https://github.com/tsilva/subtube) for Brave. Replace the channel ID and name below and point `SUBTUBE_DOWNLOADS` at the extension's download folder.

```sh
scripts/tubescribe channels CHANNEL_ID "Channel name"
scripts/tubescribe crawl
```

Open the watch links in the library's `pending.json` with Subtube enabled. After it saves the captions, run `scripts/tubescribe import` and refresh **Library**. Future crawls skip saved transcripts.

Ask Codex in this checkout to “Prepare my next briefing” or [write an edition yourself](docs/guide.md#write-an-edition). The [local guide](docs/guide.md) covers collection, search, backups and importing earlier archives.

## License

[MIT](LICENSE)
