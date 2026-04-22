# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a single-purpose wiki scraper (`download.py`) that downloads pages from an internal NWCD wiki and converts them to Markdown. It uses Selenium WebDriver with Chrome, with support for parallel workers and resumable downloads.

## Running

```bash
python download.py
```

## Dependencies

```bash
pip install selenium beautifulsoup4 markdownify
```

Requires Chrome/Chromium installed locally.

## How It Works

- **Phase 1**: Opens Chrome with a persistent profile (`chrome_profile/`), prompts for manual login if needed, collects all wiki links from the index page, then downloads the first 50 pages sequentially.
- **Phase 2**: Spawns 3 parallel Chrome workers (each with a copied profile) to download the remaining pages concurrently.
- **Output**: Markdown files written to `output/` directory. Link cache stored at `output/_links.json`. Failed downloads logged to `output/_failed.json`.

## Key Configuration (in `download.py`)

| Constant | Value | Description |
|----------|-------|-------------|
| `BASE_URL` | `https://nwcd-wiki.zhy.aws-border.cn` | Target wiki domain |
| `NUM_WORKERS` | `3` | Parallel Chrome instances in Phase 2 |
| `SEQUENTIAL_MAX` | `50` | Pages downloaded sequentially before parallel phase |
| `CHROME_PROFILE_DIR` | `./chrome_profile` | Persistent Chrome profile for login session |
| `WORKER_PROFILE_BASE` | `./.worker_profiles` | Temporary copied profiles for workers (cleaned up after run) |

## Important Notes

- **Manual login required on first run**: The script opens a browser window and waits up to 5 minutes for the user to log in (username/password + security key). The session persists in `chrome_profile/` for ~20 hours.
- **Resumable**: Already-downloaded files are skipped on subsequent runs. Delete `output/_links.json` to force re-scraping the index.
- **Graceful shutdown**: Press Ctrl+C to trigger the shutdown event and stop workers cleanly.
- There is no test suite, build system, or package configuration.
