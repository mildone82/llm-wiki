# Wiki Scraper

Download wiki pages as Markdown with parallel workers and persistent Chrome login session.

## Prerequisites

- Python 3.8+
- Google Chrome (or Chromium) installed locally

## Installation

```bash
pip install -r requirements.txt
```

## Usage

```bash
python download.py
```

### First Run — Manual Login

On the first run (or when the session expires), the script opens a Chrome window and waits up to 5 minutes for you to log in:

1. Enter your username and password
2. Complete the security key challenge
3. The script detects the successful login automatically

Your session is saved to `chrome_profile/` and remains valid for approximately 20 hours. Subsequent runs reuse this session without prompting for login.

### How It Works

1. **Phase 1 — Sequential warm-up**: The main Chrome driver logs in (if needed), collects all wiki links from the index page, caches them to `output/_links.json`, then downloads the first 10 pages sequentially.
2. **Phase 2 — Parallel workers**: The remaining pages are split among 3 parallel Chrome workers, each using a copied profile, to speed up the download.

### Output

Downloaded files are written to the `output/` directory as Markdown:

```
output/
├── _links.json          # Cached link list (auto-generated)
├── _failed.json         # Failed download log (if any)
├── index.md             # Wiki index page
├── some/
│   └── page.md          # Sub-page content
└── ...
```

Each `.md` file contains:
- Page title
- Source URL
- Converted page content
- A `## Sub-page Links` section listing all internal wiki links found on that page

### Resume / Re-run

Already-downloaded files are skipped automatically. To force a full re-scrape (including re-collecting links from the index page), delete `output/_links.json` before running again.

### Stop Gracefully

Press `Ctrl+C` to send a shutdown signal. Workers finish their current page and exit cleanly.
