#!/usr/bin/env python3
"""
Website Image Downloader
========================
Crawls every page on a domain and downloads ALL images found in HTML —
including hidden ones, lazy-loaded ones, srcset, og:image, CSS backgrounds, etc.

Supports both static HTML sites and JS-heavy sites (React, Vue, Next.js, etc.)

Requirements:
    pip install requests beautifulsoup4 playwright cssutils
    playwright install chromium

Usage:
    python site_image_downloader.py https://example.com
    python site_image_downloader.py https://example.com --output ./my_images
    python site_image_downloader.py https://example.com --static-only   # skip playwright
    python site_image_downloader.py https://example.com --js-only       # skip requests
    python site_image_downloader.py https://example.com --workers 10    # parallel downloads
    python site_image_downloader.py https://example.com/page --single-page  # this URL only (scroll + images, no crawl)
"""

import os
import re
import sys
import time
import hashlib
import argparse
import urllib.parse
from pathlib import Path
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

# Optional line sink for web UI / API (set per crawl via log_callback)
_LOG_CALLBACK: Optional[Callable[[str], None]] = None


def _emit(message: str = "") -> None:
    """Print to stdout and optionally forward to log_callback."""
    print(message)
    if _LOG_CALLBACK is not None:
        _LOG_CALLBACK(message)

def _configure_stdio_utf8() -> None:
    """Avoid UnicodeEncodeError on Windows consoles when printing emoji."""
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


_configure_stdio_utf8()

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("❌  Missing deps. Run:  pip install requests beautifulsoup4 cssutils")
    sys.exit(1)

# Playwright is optional (used for JS sites)
try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

# cssutils for extracting background-image URLs from <style> blocks
try:
    import cssutils
    cssutils.log.setLevel("CRITICAL")  # silence warnings
    HAS_CSSUTILS = True
except ImportError:
    HAS_CSSUTILS = False


# ── Constants ─────────────────────────────────────────────────────────────────

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg",
    ".bmp", ".ico", ".tiff", ".tif", ".avif", ".heic",
}

IMAGE_MIME_TYPES = {
    "image/jpeg", "image/png", "image/gif", "image/webp",
    "image/svg+xml", "image/bmp", "image/ico", "image/x-icon",
    "image/tiff", "image/avif",
}

SKIP_EXTENSIONS = {
    ".css", ".js", ".json", ".xml", ".txt", ".pdf",
    ".zip", ".tar", ".gz", ".mp4", ".mp3", ".woff",
    ".woff2", ".ttf", ".eot",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


# ── URL helpers ───────────────────────────────────────────────────────────────

def normalize_url(url: str, base: str) -> str | None:
    """Resolve a potentially relative URL against a base, return None if invalid."""
    try:
        url = url.strip()
        if not url or url.startswith("data:") or url.startswith("javascript:") or url.startswith("#"):
            return None
        resolved = urllib.parse.urljoin(base, url)
        parsed = urllib.parse.urlparse(resolved)
        if parsed.scheme not in ("http", "https"):
            return None
        # Strip fragment
        return urllib.parse.urlunparse(parsed._replace(fragment=""))
    except Exception:
        return None


def same_domain(url: str, base_domain: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower().lstrip("www.")
    return host == base_domain or host.endswith("." + base_domain)


# Paths like /it/image/jpeg (schema fragments), not real image files
_BOGUS_IMAGE_PATH = re.compile(
    r"/image/(?:jpeg|jpg|png|gif|webp|svg\+xml|svg|avif|bmp|ico|tiff)(?:/)?$",
    re.IGNORECASE,
)


def _path_has_image_extension(path: str) -> bool:
    p = (path or "").lower().split("?")[0]
    return any(p.endswith(ext) for ext in IMAGE_EXTENSIONS)


def looks_like_image_url(url: str) -> bool:
    """True only for URLs that plausibly point at an image file."""
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or ""
    if _BOGUS_IMAGE_PATH.search(path):
        return False
    if _path_has_image_extension(path):
        return True
    q = (parsed.query or "").lower()
    return any(ext.lstrip(".") in q for ext in IMAGE_EXTENSIONS)


def _download_headers(img_url: str) -> dict:
    headers = dict(HEADERS)
    parsed = urllib.parse.urlparse(img_url)
    headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
    return headers


def url_to_filename(url: str, dest_dir: Path, content_type: str = "") -> Path:
    """Generate a safe unique filename from a URL."""
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.rstrip("/")
    name = os.path.basename(path) or "image"
    name = re.sub(r'[\\/*?:"<>|]', "_", name)

    # Make sure it has an image extension
    stem, ext = os.path.splitext(name)
    if ext.lower() not in IMAGE_EXTENSIONS:
        if "svg" in content_type:
            ext = ".svg"
        elif "png" in content_type:
            ext = ".png"
        elif "gif" in content_type:
            ext = ".gif"
        elif "webp" in content_type:
            ext = ".webp"
        else:
            ext = ".jpg"
        name = stem + ext

    # Avoid collisions with a short hash
    url_hash = hashlib.md5(url.encode()).hexdigest()[:8]
    stem, ext = os.path.splitext(name)
    unique_name = f"{stem}_{url_hash}{ext}"

    return dest_dir / unique_name


# ── Image URL extraction ──────────────────────────────────────────────────────

def _first_url_from_srcset_part(part: str) -> str | None:
    """Return the first URL token from a srcset fragment, or None if empty."""
    tokens = part.strip().split()
    return tokens[0] if tokens else None


def extract_images_from_html(html: str, page_url: str) -> set[str]:
    """Extract every possible image URL from an HTML string."""
    images: set[str] = set()
    soup = BeautifulSoup(html, "html.parser")

    def add(url):
        resolved = normalize_url(url, page_url)
        if resolved:
            images.add(resolved)

    # 1. <img src>, <img data-src>, <img data-lazy-src>, etc.
    for tag in soup.find_all("img"):
        for attr in ("src", "data-src", "data-lazy-src", "data-original",
                     "data-srcset", "srcset", "data-lazy", "data-image",
                     "data-bg", "data-background", "data-full-size-url",
                     "data-hi-res-src", "data-zoom-image"):
            val = tag.get(attr, "")
            if not val or not str(val).strip():
                continue
            # srcset can have multiple URLs: "img.jpg 1x, img2x.jpg 2x"
            if "," in val or " " in val:
                for part in val.split(","):
                    src = _first_url_from_srcset_part(part)
                    if src:
                        add(src)
            else:
                add(val)

    # 2. <source srcset> inside <picture>
    for tag in soup.find_all("source"):
        for attr in ("srcset", "src", "data-srcset"):
            val = tag.get(attr, "")
            if not val or not str(val).strip():
                continue
            for part in val.split(","):
                src = _first_url_from_srcset_part(part)
                if src:
                    add(src)

    # 3. <meta property="og:image">, <meta name="twitter:image">, etc.
    for tag in soup.find_all("meta"):
        prop = tag.get("property", "") + tag.get("name", "")
        if "image" in prop.lower():
            add(tag.get("content", ""))

    # 4. <link rel="image_src"> or apple-touch-icon
    for tag in soup.find_all("link"):
        rel = " ".join(tag.get("rel", []))
        if "icon" in rel or "image" in rel or "apple-touch" in rel:
            add(tag.get("href", ""))

    # 5. <video poster>
    for tag in soup.find_all("video"):
        add(tag.get("poster", ""))

    # 6. Inline style: background-image: url(...)
    bg_pattern = re.compile(r'url\(["\']?([^)"\']+)["\']?\)', re.IGNORECASE)
    for tag in soup.find_all(style=True):
        for m in bg_pattern.finditer(tag["style"]):
            add(m.group(1))

    # 7. <style> blocks — parse CSS for background-image
    for style_tag in soup.find_all("style"):
        css_text = style_tag.string or ""
        for m in bg_pattern.finditer(css_text):
            add(m.group(1))

    # 8. Any tag with a data-* attribute containing an image URL
    img_url_pattern = re.compile(
        r'https?://[^\s"\'<>]+\.(?:jpg|jpeg|png|gif|webp|svg|avif|bmp)',
        re.IGNORECASE,
    )
    for m in img_url_pattern.finditer(html):
        add(m.group(0))

    return {u for u in images if looks_like_image_url(u)}


def extract_links_from_html(html: str, page_url: str, base_domain: str) -> set[str]:
    """Extract all same-domain page links for crawling."""
    links: set[str] = set()
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("a", href=True):
        url = normalize_url(tag["href"], page_url)
        if url and same_domain(url, base_domain):
            # Skip non-page links
            parsed = urllib.parse.urlparse(url)
            if os.path.splitext(parsed.path)[1].lower() in SKIP_EXTENSIONS:
                continue
            links.add(url)
    return links


# ── Page fetchers ─────────────────────────────────────────────────────────────

def fetch_static(url: str, session: requests.Session) -> str | None:
    """Fetch page HTML using requests (fast, for static sites)."""
    try:
        resp = session.get(url, headers=HEADERS, timeout=15, allow_redirects=True)
        ct = resp.headers.get("content-type", "")
        if "html" not in ct:
            return None
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        _emit(f"  ⚠️  Static fetch failed for {url}: {exc}")
        return None


def fetch_js(url: str, page) -> str | None:
    """Fetch fully-rendered HTML using Playwright (for JS sites)."""
    try:
        page.goto(url, wait_until="networkidle", timeout=20000)
        # Scroll to trigger lazy loading
        page.evaluate("""
            async () => {
                await new Promise(resolve => {
                    let total = document.body.scrollHeight;
                    let current = 0;
                    const step = 300;
                    const timer = setInterval(() => {
                        window.scrollBy(0, step);
                        current += step;
                        if (current >= total) {
                            clearInterval(timer);
                            resolve();
                        }
                    }, 80);
                });
            }
        """)
        time.sleep(0.5)
        return page.content()
    except PWTimeout:
        _emit(f"  ⚠️  JS fetch timed out for {url}")
        return None
    except Exception as exc:
        _emit(f"  ⚠️  JS fetch failed for {url}: {exc}")
        return None


# ── Downloader ────────────────────────────────────────────────────────────────

def download_image(img_url: str, dest_dir: Path, session: requests.Session) -> bool:
    """Download a single image. Returns True on success."""
    headers = _download_headers(img_url)
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = session.get(img_url, headers=headers, timeout=20, stream=True)
            resp.raise_for_status()
            ct = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            is_image_ct = (
                not ct
                or "image" in ct
                or ct in ("application/octet-stream", "binary/octet-stream")
            )
            if not is_image_ct and not _path_has_image_extension(
                urllib.parse.urlparse(img_url).path
            ):
                _emit(f"    ⏭️  Skipped {img_url[:80]}  (Content-Type: {ct or 'unknown'})")
                return False
            dest = url_to_filename(img_url, dest_dir, ct)
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)
            size_kb = dest.stat().st_size // 1024
            _emit(f"    ✅  {dest.name}  ({size_kb} KB)")
            return True
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    _emit(f"    ⚠️  Failed {img_url[:80]}: {last_exc}")
    return False


def download_image_playwright(img_url: str, dest_dir: Path, page) -> bool:
    """Retry a failed download using the browser session (cookies, TLS, Referer)."""
    try:
        parsed = urllib.parse.urlparse(img_url)
        headers = {
            **_download_headers(img_url),
            "Referer": f"{parsed.scheme}://{parsed.netloc}/",
        }
        resp = page.request.get(img_url, headers=headers, timeout=30_000)
        if not resp.ok:
            return False
        ct = resp.headers.get("content-type", "")
        ct_lower = (ct or "").split(";")[0].strip().lower()
        if ct_lower and "image" not in ct_lower and "octet-stream" not in ct_lower:
            if not _path_has_image_extension(parsed.path):
                return False
        body = resp.body()
        if not body:
            return False
        dest = url_to_filename(img_url, dest_dir, ct)
        dest.write_bytes(body)
        size_kb = dest.stat().st_size // 1024
        _emit(f"    ✅  {dest.name}  ({size_kb} KB)  [browser retry]")
        return True
    except Exception:
        return False


# ── Crawler ───────────────────────────────────────────────────────────────────

def crawl(
    start_url: str,
    output_dir: Path,
    use_static: bool = True,
    use_js: bool = True,
    workers: int = 6,
    log_callback: Optional[Callable[[str], None]] = None,
    single_page: bool = False,
):
    global _LOG_CALLBACK
    _LOG_CALLBACK = log_callback
    try:
        parsed_start = urllib.parse.urlparse(start_url)
        base_domain = parsed_start.netloc.lower().lstrip("www.")
        output_dir.mkdir(parents=True, exist_ok=True)

        visited_pages: set[str] = set()
        queued_pages: deque[str] = deque([start_url])
        found_images: set[str] = set()
        downloaded = 0
        failed = 0

        session = requests.Session()
        session.headers.update(HEADERS)

        _emit(f"\n🌐  Target domain : {base_domain}")
        _emit(f"📁  Output dir    : {output_dir.resolve()}")
        mode_bits = []
        if single_page:
            mode_bits.append("single URL (no crawl)")
        mode_bits.append(
            "static+JS" if use_static and use_js else "static-only" if use_static else "JS-only"
        )
        _emit(f"⚙️   Mode          : {' — '.join(mode_bits)}")
        _emit(f"🔀  Workers       : {workers}\n")
        if single_page:
            _emit(f"📌  Single page   : {start_url}\n")

        playwright_ctx = None
        pw_browser = None
        pw_page = None

        if use_js and HAS_PLAYWRIGHT:
            _emit("🎭  Starting Playwright browser …")
            try:
                playwright_ctx = sync_playwright().start()
                pw_browser = playwright_ctx.chromium.launch(headless=True)
                pw_page = pw_browser.new_page()
                pw_page.set_extra_http_headers(HEADERS)
            except Exception as exc:
                _emit(f"⚠️  Could not start Chromium: {exc}")
                _emit("    Install browsers:  py -m playwright install chromium")
                if playwright_ctx:
                    try:
                        playwright_ctx.stop()
                    except Exception:
                        pass
                playwright_ctx = None
                pw_browser = None
                pw_page = None
                use_js = False
                if not use_static:
                    _emit("❌  JS-only mode needs a working browser. Exiting.")
                    return
        elif use_js and not HAS_PLAYWRIGHT:
            _emit("⚠️   Playwright not installed — falling back to static mode only.")
            _emit("    Install with:  pip install playwright && playwright install chromium\n")
            use_js = False

        try:
            # ── Phase 1: Crawl all pages ──────────────────────────────────────
            _emit("=" * 60)
            _emit(
                "PHASE 1 — "
                + ("Single page (scroll + collect)" if single_page else "Crawling pages & collecting image URLs")
            )
            _emit("=" * 60)

            while queued_pages:
                page_url = queued_pages.popleft()
                if page_url in visited_pages:
                    continue
                visited_pages.add(page_url)
                _emit(f"\n📄  [{len(visited_pages)}] {page_url}")

                html = None

                if use_static:
                    html = fetch_static(page_url, session)

                if use_js and pw_page:
                    js_html = fetch_js(page_url, pw_page)
                    if js_html:
                        js_images = extract_images_from_html(js_html, page_url)
                        found_images.update(js_images)
                        if not html:
                            html = js_html

                if not html:
                    continue

                page_images = extract_images_from_html(html, page_url)
                new_images = page_images - found_images
                found_images.update(page_images)
                _emit(f"    🖼️   {len(new_images)} new images  (total: {len(found_images)})")

                if single_page:
                    _emit("    ⏭️   Single-page mode — not following links.")
                else:
                    links = extract_links_from_html(html, page_url, base_domain)
                    new_links = links - visited_pages - set(queued_pages)
                    for link in new_links:
                        queued_pages.append(link)
                    if new_links:
                        _emit(f"    🔗  {len(new_links)} new pages queued  (queue: {len(queued_pages)})")

            _emit(f"\n{'='*60}")
            _emit(f"✅  Crawl complete — {len(visited_pages)} pages, {len(found_images)} images found")
            _emit(f"{'='*60}\n")

            if not found_images:
                _emit("ℹ️   No images found. Exiting.")
                return

            _emit("PHASE 2 — Downloading images")
            _emit("=" * 60)

            image_list = list(found_images)
            failed_urls: list[str] = []

            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(download_image, url, output_dir, session): url
                    for url in image_list
                }
                for future in as_completed(futures):
                    url = futures[future]
                    if future.result():
                        downloaded += 1
                    else:
                        failed += 1
                        failed_urls.append(url)

            if failed_urls and pw_page:
                _emit(f"\nPHASE 2b — Retrying {len(failed_urls)} failed URL(s) via browser …")
                _emit("=" * 60)
                still_failed: list[str] = []
                for url in failed_urls:
                    if download_image_playwright(url, output_dir, pw_page):
                        downloaded += 1
                        failed -= 1
                    else:
                        still_failed.append(url)
                failed_urls = still_failed

            if failed_urls:
                failed_list = output_dir / "failed_urls.txt"
                failed_list.write_text("\n".join(failed_urls) + "\n", encoding="utf-8")
                _emit(f"\n📋  {len(failed_urls)} URL(s) still failed — listed in {failed_list.name}")

        finally:
            if pw_browser:
                pw_browser.close()
            if playwright_ctx:
                playwright_ctx.stop()

        _emit(f"\n{'='*60}")
        _emit("🏁  DONE")
        _emit(f"    Pages crawled   : {len(visited_pages)}")
        _emit(f"    Images found    : {len(found_images)}")
        _emit(f"    Downloaded      : {downloaded}")
        _emit(f"    Failed/skipped  : {failed}")
        _emit(f"    Saved to        : {output_dir.resolve()}")
        _emit(f"{'='*60}")
    finally:
        _LOG_CALLBACK = None


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Download ALL images from every page of a website.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("url", help="Starting URL (e.g. https://example.com)")
    parser.add_argument(
        "--output", "-o", default="site_images",
        help="Output directory (default: site_images)",
    )
    parser.add_argument(
        "--static-only", action="store_true",
        help="Use requests only — no Playwright (faster, misses JS-rendered images)",
    )
    parser.add_argument(
        "--js-only", action="store_true",
        help="Use Playwright only — slower but handles all JS sites",
    )
    parser.add_argument(
        "--workers", "-w", type=int, default=6,
        help="Parallel download threads (default: 6)",
    )
    parser.add_argument(
        "--single-page",
        action="store_true",
        help="Only this URL: scroll (Playwright) and collect images here; do not crawl the rest of the site",
    )
    args = parser.parse_args()

    url = args.url
    if not url.startswith("http"):
        url = "https://" + url

    use_static = not args.js_only
    use_js = not args.static_only

    crawl(
        start_url=url,
        output_dir=Path(args.output),
        use_static=use_static,
        use_js=use_js,
        workers=args.workers,
        single_page=args.single_page,
    )


if __name__ == "__main__":
    main()
