"""
Wiki Scraper - Parallel download with persistent Chrome profile.

Features:
  - Phase 1: Main driver logs in + collects links + downloads first 50 pages sequentially
  - Phase 2: 3 parallel Chrome workers download the rest with copied profiles
  - Persistent Chrome profile (login once, valid ~20h)
  - Resumes (skips already downloaded files)
  - Thread-safe progress reporting, no URL duplication

Usage:
  python download.py
"""

import os
import re
import sys
import time
import json
import shutil
import signal
import threading
from urllib.parse import urlparse

from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait
from selenium.common.exceptions import TimeoutException
from bs4 import BeautifulSoup
from markdownify import markdownify as md

BASE_URL = "https://nwcd-wiki.zhy.aws-border.cn"
INDEX_URL = f"{BASE_URL}/index"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(SCRIPT_DIR, "output")
LINKS_CACHE = os.path.join(OUTPUT_DIR, "_links.json")
CHROME_PROFILE_DIR = os.path.join(SCRIPT_DIR, "chrome_profile")
WORKER_PROFILE_BASE = os.path.join(SCRIPT_DIR, ".worker_profiles")

NUM_WORKERS = 3
SEQUENTIAL_MAX = 10  # warm-up pages before parallel phase

stats_lock = threading.Lock()
stats = {"downloaded": 0, "skipped": 0, "failed": 0, "done": 0, "total": 0}
failed_list_lock = threading.Lock()
failed_list = []
shutdown_event = threading.Event()


def sanitize_filename(url):
    path = urlparse(url).path.strip("/")
    if not path:
        path = "index"
    path = re.sub(r"\.html$", "", path)
    safe = re.sub(r'[<>:"|?*#]', "_", path)
    safe = safe.replace("\\", "/")
    if not safe.endswith(".md"):
        safe += ".md"
    return safe


def file_exists(url):
    return os.path.exists(os.path.join(OUTPUT_DIR, sanitize_filename(url)))


def print_progress():
    with stats_lock:
        d = stats["done"]
        t = stats["total"]
        pct = d / t if t else 0
        bar_w = 40
        filled = int(bar_w * pct)
        bar = "█" * filled + "░" * (bar_w - filled)
        line = (f"  [{bar}] {d}/{t} ({pct:.0%}) "
                f"| ok: {stats['downloaded']} | skip: {stats['skipped']} "
                f"| fail: {stats['failed']}")
        # In parallel mode avoid \r collisions; print fresh line every 10
        is_parallel = threading.active_count() > 1
        if is_parallel:
            if d % 10 == 0 or d == t or d <= 3:
                print(line)
        else:
            if d % 10 == 0 or d == t or d <= 3:
                print(line)
            else:
                sys.stdout.write(f"\r{line}  ")
                sys.stdout.flush()


def create_driver(profile_dir):
    options = webdriver.ChromeOptions()
    options.add_argument("--no-sandbox")
    options.add_argument("--window-size=1280,900")
    options.add_argument("--log-level=3")
    options.add_argument("--silent")
    options.add_argument("--disable-gpu")
    options.add_argument(f"--user-data-dir={profile_dir}")
    options.add_experimental_option("excludeSwitches", ["enable-logging"])
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(30)
    return driver


def wait_for_login(driver):
    print("\n" + "=" * 50)
    print("  Browser opened. Log in manually.")
    print("  (user/password + security key)")
    print("  Waiting up to 5 min...")
    print("=" * 50 + "\n")
    driver.get(INDEX_URL)
    WebDriverWait(driver, 300).until(
        lambda d: "authentication" not in d.page_source.lower()
        or "index" in d.title.lower()
    )
    time.sleep(3)
    print("✓ Login detected!\n")


def collect_all_links(driver):
    if os.path.exists(LINKS_CACHE):
        with open(LINKS_CACHE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached:
            print(f"✓ Loaded {len(cached)} links from cache")
            return cached
        print("Cache is empty, re-collecting...")

    print("Collecting links from index page...")
    driver.get(INDEX_URL)
    time.sleep(2)

    links = driver.execute_script("""
        const base = arguments[0];
        const skip = /\\.(png|jpg|jpeg|gif|svg|pdf|zip|tar|gz|css|js|ico)$/i;
        const results = new Set();
        document.querySelectorAll('a[href]').forEach(a => {
            try {
                const url = new URL(a.href, base);
                const clean = url.origin + url.pathname;
                if (clean.startsWith(base) && clean !== base && clean !== base + '/'
                    && !skip.test(clean) && !clean.toLowerCase().includes('midway')
                    && !clean.toLowerCase().includes('login')) {
                    results.add(clean);
                }
            } catch(e) {}
        });
        return Array.from(results).sort();
    """, BASE_URL)

    print(f"✓ Found {len(links)} unique links")
    with open(LINKS_CACHE, "w", encoding="utf-8") as f:
        json.dump(links, f, ensure_ascii=False)
    return links


def download_page(driver, url):
    filename = sanitize_filename(url)
    filepath = os.path.join(OUTPUT_DIR, filename)
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    try:
        driver.get(url)
        time.sleep(0.5)
    except TimeoutException:
        try:
            driver.execute_script("window.stop()")
            driver.get("about:blank")
        except Exception:
            pass
        with failed_list_lock:
            failed_list.append({"url": url, "error": "Page load timeout (>30s)"})
        return False

    try:
        current_url = driver.current_url
        page_start = driver.page_source[:500]
        if "midway" in current_url.lower() or \
           "authentication" in page_start.lower():
            with failed_list_lock:
                failed_list.append({"url": url, "error": "Auth redirect"})
            return False

        soup = BeautifulSoup(driver.page_source, "html.parser")

        content_el = None
        for sel in ["article", "main", ".wiki-content", ".content",
                     ".markdown-body", "#content", "#main-content",
                     ".page-content"]:
            content_el = soup.select_one(sel)
            if content_el and len(content_el.get_text(strip=True)) > 50:
                break
            content_el = None

        if not content_el:
            content_el = soup.find("body")
        if not content_el:
            with failed_list_lock:
                failed_list.append({"url": url, "error": "No content"})
            return False

        # Extract sub-page links before stripping tags
        skip_re = re.compile(r'\.(png|jpg|jpeg|gif|svg|pdf|zip|tar|gz|css|js|ico)$', re.I)
        sub_links = set()
        for a in content_el.find_all("a", href=True):
            try:
                href = a["href"]
                resolved = driver.execute_script("return new URL(arguments[0], arguments[1]).href", href, url)
                if resolved.startswith(BASE_URL) and resolved != BASE_URL and resolved != BASE_URL + "/" \
                        and not skip_re.search(resolved) and "midway" not in resolved.lower() \
                        and "login" not in resolved.lower():
                    sub_links.add(resolved)
            except Exception:
                continue

        for tag in content_el.find_all(["script", "style", "nav", "footer"]):
            tag.decompose()

        title = driver.title or "Untitled"
        markdown_content = md(str(content_el), heading_style="ATX", code_language="")
        markdown_content = re.sub(r"\n{3,}", "\n\n", markdown_content)

        # Build links section
        links_section = ""
        if sub_links:
            sorted_links = sorted(sub_links)
            links_md = "\n".join(f"- [{link}]({link})" for link in sorted_links)
            links_section = f"\n\n---\n\n## Sub-page Links\n\n{links_md}\n"

        full_md = f"# {title}\n\nSource: {url}\n\n---\n\n{markdown_content}{links_section}"

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(full_md)
        return True

    except Exception as e:
        with failed_list_lock:
            failed_list.append({"url": url, "error": str(e)})
        return False


def copy_profile(src, dst):
    """Copy Chrome profile directory, excluding lock/socket files."""
    if os.path.exists(dst):
        shutil.rmtree(dst)
    ignore = shutil.ignore_patterns(
        "SingletonLock", "SingletonSocket", "SingletonCookie",
        "*.lock", "LOCK", ".com.google.Chrome*",
    )
    shutil.copytree(src, dst, ignore=ignore)


def worker_run(worker_id, profile_dir, urls):
    """Worker thread: download an assigned chunk of URLs."""
    print(f"[Worker {worker_id}] Starting with {len(urls)} pages...")

    driver = create_driver(profile_dir)
    try:
        # Warm-up to verify copied session is valid
        driver.get(INDEX_URL)
        time.sleep(1)

        for i, url in enumerate(urls, 1):
            if shutdown_event.is_set():
                print(f"[Worker {worker_id}] Shutdown requested, stopping.")
                break

            if i <= 5 or i % 50 == 0:
                print(f"[Worker {worker_id}] [{i}/{len(urls)}] {url[:60]}...")

            ok = download_page(driver, url)
            with stats_lock:
                if ok:
                    stats["downloaded"] += 1
                else:
                    stats["failed"] += 1
                stats["done"] += 1
            print_progress()

        print(f"\n[Worker {worker_id}] Finished {len(urls)} pages.")
    except Exception as e:
        print(f"\n[Worker {worker_id}] Error: {e}")
    finally:
        driver.quit()


def partition_urls(urls, n):
    """Split URLs into n disjoint chunks (round-robin for even distribution)."""
    chunks = [[] for _ in range(n)]
    for i, url in enumerate(urls):
        chunks[i % n].append(url)
    return chunks


def _signal_handler(signum, frame):
    print("\n\nShutdown signal received, stopping workers...")
    shutdown_event.set()


signal.signal(signal.SIGINT, _signal_handler)
signal.signal(signal.SIGTERM, _signal_handler)


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # Phase 1: Main driver — login, collect links, sequential portion
    print("=" * 50)
    print("Phase 1: Main driver (login + collect + sequential)")
    print("=" * 50)

    driver = create_driver(CHROME_PROFILE_DIR)

    sequential_urls = []
    parallel_urls = []

    try:
        driver.get(INDEX_URL)
        time.sleep(3)

        if "authentication" in driver.page_source.lower() \
           and "index" not in driver.title.lower():
            print("Session expired or first run — need login.")
            wait_for_login(driver)
        else:
            print("✓ Session valid, no login needed!\n")

        all_links = collect_all_links(driver)
        if not all_links:
            print("No links found!")
            return

        to_download = [u for u in all_links if not file_exists(u)]
        already = len(all_links) - len(to_download)

        with stats_lock:
            stats["total"] = len(all_links)
            stats["skipped"] = already
            stats["done"] = already

        print(f"\nTotal: {len(all_links)} | Already done: {already} | To download: {len(to_download)}\n")

        if already:
            print_progress()

        # Sequential phase: only a small warm-up (max 50), rest go parallel
        seq_count = min(SEQUENTIAL_MAX, len(to_download))
        sequential_urls = to_download[:seq_count]
        parallel_urls = to_download[seq_count:]

        if sequential_urls:
            print(f"\nDownloading {len(sequential_urls)} pages sequentially...")
            for i, url in enumerate(sequential_urls, 1):
                if shutdown_event.is_set():
                    print("\nInterrupted during sequential phase.")
                    return
                print(f"  [{i}/{len(sequential_urls)}] {url[:80]}...", end=" ", flush=True)
                ok = download_page(driver, url)
                status = "OK" if ok else "FAIL"
                print(status)
                with stats_lock:
                    if ok:
                        stats["downloaded"] += 1
                    else:
                        stats["failed"] += 1
                    stats["done"] += 1
                print_progress()

        print(f"\n✓ Sequential done. {len(parallel_urls)} pages for parallel workers.\n")

    except KeyboardInterrupt:
        print("\n\nInterrupted during sequential phase.")
        return
    except Exception as e:
        print(f"\nFatal error in sequential phase: {e}")
        import traceback
        traceback.print_exc()
        return
    finally:
        driver.quit()

    # Phase 2: Parallel workers
    if not parallel_urls:
        print("No pages left for parallel workers.")
    else:
        print("=" * 50)
        print(f"Phase 2: {NUM_WORKERS} parallel workers")
        print("=" * 50)

        # Copy profile for each worker so they don't conflict on locks
        print("Copying Chrome profile for workers...")
        worker_profiles = []
        for i in range(NUM_WORKERS):
            wp = os.path.join(WORKER_PROFILE_BASE, f"worker_{i}")
            copy_profile(CHROME_PROFILE_DIR, wp)
            worker_profiles.append(wp)
        print("✓ Profiles ready\n")

        # Partition URLs into disjoint chunks — no duplication
        chunks = partition_urls(parallel_urls, NUM_WORKERS)
        for i, c in enumerate(chunks):
            print(f"  Worker {i + 1}: {len(c)} pages")
        print()

        threads = []
        for i in range(NUM_WORKERS):
            if not chunks[i]:
                continue
            t = threading.Thread(
                target=worker_run,
                args=(i + 1, worker_profiles[i], chunks[i]),
                name=f"Worker-{i + 1}",
                daemon=True,
            )
            t.start()
            threads.append(t)
            time.sleep(3)  # Stagger starts to avoid port races

        for t in threads:
            t.join()

    # Summary
    with stats_lock:
        print(f"\n\n{'=' * 50}")
        print(f"  ✓ Complete!")
        print(f"    Total:      {stats['total']}")
        print(f"    Downloaded: {stats['downloaded']}")
        print(f"    Skipped:    {stats['skipped']}")
        print(f"    Failed:     {stats['failed']}")
        print(f"    Output:     {OUTPUT_DIR}")
        if failed_list:
            fail_path = os.path.join(OUTPUT_DIR, "_failed.json")
            with open(fail_path, "w", encoding="utf-8") as f:
                json.dump(failed_list, f, indent=2, ensure_ascii=False)
            print(f"    See _failed.json for details")
        print(f"{'=' * 50}\n")

    # Cleanup temporary worker profiles
    if os.path.exists(WORKER_PROFILE_BASE):
        shutil.rmtree(WORKER_PROFILE_BASE)
        print("Cleaned up worker profiles.")


if __name__ == "__main__":
    main()
