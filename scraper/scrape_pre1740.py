import argparse
import re
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

from scrape_magisterium import SKIP_PATH_PARTS, save_url
from scraper_utils import BASE_CORPUS, ScraperStats, build_session

ALREADY_CRAWLED = {
    "councils", "pius12", "pius11", "ben15", "pius10", "leo13", "pius09", "greg16", "ben14",
}
POST_1958 = {
    "john23", "johnxxiii", "paul06", "paul6", "jp1", "jp01", "jp2", "jp02", "ben16", "francis", "leo14",
}
NON_POPE_SLUGS = (
    "about", "contact", "search", "category", "tag", "author", "page", "guide", "document",
    "links", "privacy", "donate", "sitemap", "all", "encyclicals", "wp-",
)
POPE_SLUG_RE = re.compile(r"^[a-z]{3,12}\d{0,2}$", re.IGNORECASE)


def discover_pope_indexes(session: requests.Session) -> list[tuple[str, str]]:
    resp = session.get("https://www.papalencyclicals.net/", timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    found: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        full = urljoin("https://www.papalencyclicals.net/", a["href"]).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.netloc != "www.papalencyclicals.net":
            continue
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0].lower() == "category":
            slug = parts[1].lower()
        elif len(parts) == 1:
            slug = parts[0].lower()
        else:
            continue

        if slug in ALREADY_CRAWLED or slug in POST_1958:
            continue
        if any(bad in slug for bad in NON_POPE_SLUGS):
            continue
        if not POPE_SLUG_RE.match(slug):
            continue
        # Prefere URL de /category/<slug> quando disponível
        if slug not in found or "/category/" in full:
            found[slug] = full

    return sorted(found.items())


def discover_pope_documents(session: requests.Session, pope_slug: str, index_url: str) -> list[str]:
    to_visit = [index_url]
    visited_pages: set[str] = set()
    doc_links: list[str] = []
    seen_docs: set[str] = set()
    prefix = f"/{pope_slug}/"

    while to_visit:
        page_url = to_visit.pop(0)
        if page_url in visited_pages:
            continue
        visited_pages.add(page_url)

        resp = session.get(page_url, timeout=25)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")

        for a in soup.find_all("a", href=True):
            full = urljoin(page_url, a["href"]).split("#")[0].rstrip("/")
            parsed = urlparse(full)
            if parsed.netloc != "www.papalencyclicals.net":
                continue
            path = parsed.path.rstrip("/")
            low_path = path.lower()
            if "/page/" in low_path and f"/category/{pope_slug}/" in low_path:
                if full not in visited_pages and full not in to_visit:
                    to_visit.append(full)
                continue
            if any(part in low_path.split("/") for part in SKIP_PATH_PARTS):
                continue
            if low_path.startswith(prefix) and len(path) > len(prefix):
                if full not in seen_docs:
                    seen_docs.add(full)
                    doc_links.append(full)

    return doc_links


def run(limit: int | None = None, force: bool = False) -> ScraperStats:
    stats = ScraperStats("pre1740_popes")
    out_dir = BASE_CORPUS / "02_magisterio_papal"
    out_dir.mkdir(parents=True, exist_ok=True)

    session = build_session()
    print("=== Crawling Additional Pre-1958 Papal Indexes ===")
    indexes = discover_pope_indexes(session)
    print(f"Found {len(indexes)} extra pope indexes")

    candidates: list[tuple[str, str]] = []
    for pope_slug, idx_url in indexes:
        try:
            links = discover_pope_documents(session, pope_slug, idx_url)
            for url in links:
                candidates.append((pope_slug, url))
            if limit is not None and len(candidates) >= limit:
                break
        except Exception as e:
            stats.errors += 1
            print(f"   [ERROR] {idx_url}: {e}")

    if limit is not None:
        candidates = candidates[:limit]

    visited: set[str] = set()
    for author, url in tqdm(candidates, desc="Pre-1740 / Extra Popes", unit="doc"):
        try:
            save_url(
                session,
                url,
                out_dir,
                author,
                "02_magisterio_papal",
                "Papal Document",
                stats,
                force=force,
                visited=visited,
            )
            time.sleep(0.4)
        except Exception:
            stats.errors += 1

    print(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape additional pre-1958 papal documents")
    parser.add_argument("--limit", type=int, default=None, help="Optional max items (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force)
