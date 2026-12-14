import argparse
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

from corpus_schema import build_document, clean_text, write_document
from scraper_utils import BASE_CORPUS, ScraperStats, build_session, extract_year, slugify

INDEX_SOURCES = [
    {"category": "01_concilios", "type": "Ecumenical Council", "url": "https://www.papalencyclicals.net/councils"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius12"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius11"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/ben15"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius10"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/leo13"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius09"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/greg16"},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/ben14"},
]

SKIP_PATH_PARTS = ("category", "tag", "author", "page", "wp-", "feed", "about", "contact", "search")


def discover_links(session: requests.Session, index_url: str, category: str) -> list[str]:
    resp = session.get(index_url, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    base_prefix = urlparse(index_url).path.rstrip("/")
    links: list[str] = []
    seen: set[str] = set()

    for a in soup.find_all("a", href=True):
        full = urljoin(index_url, a["href"]).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.netloc != "www.papalencyclicals.net":
            continue
        path = parsed.path.rstrip("/")
        if not path or path == base_prefix:
            continue
        if any(part in path.lower().split("/") for part in SKIP_PATH_PARTS):
            continue
        if category == "01_concilios":
            if "/councils/" not in path or "ecum21" in path.lower() or "vatican-ii" in path.lower():
                continue
        elif not path.startswith(base_prefix + "/"):
            continue
        if full not in seen:
            seen.add(full)
            links.append(full)
    return links


def extract_blocks(html: str) -> tuple[str, list[dict]]:
    soup = BeautifulSoup(html, "lxml")
    title_tag = soup.find("h1") or soup.find("title")
    title = clean_text(title_tag.get_text(" ", strip=True)) if title_tag else "Untitled"

    for tag in soup(["script", "style", "nav", "header", "footer", "aside"]):
        tag.decompose()

    root = soup.find("article") or soup.find("main") or soup.body or soup
    blocks: list[dict] = []

    for el in root.find_all(["h2", "h3", "p", "li"]):
        if el.find_parent(["p", "li"]) is not None:
            continue
        txt = clean_text(el.get_text(" ", strip=True))
        min_len = 25 if el.name in ("h2", "h3", "li") else 35
        if len(txt) < min_len:
            continue
        low = txt.lower()
        if any(s in low for s in ("copyright ©", "all rights reserved", "papal encyclicals online")):
            continue
        blocks.append({"paragraph": len(blocks) + 1, "text": txt})

    return title, blocks


def fetch_page(session: requests.Session, url: str) -> tuple[str, str, list[dict]]:
    resp = session.get(url, timeout=25)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    title, blocks = extract_blocks(resp.text)
    return resp.text, title, blocks


def expand_council_subpages(index_url: str, html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    base_slug = urlparse(index_url).path.rstrip("/").split("/")[-1].lower()
    keyword = "trent" if "trent" in base_slug else base_slug
    out: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        full = urljoin(index_url, a["href"]).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.netloc != "www.papalencyclicals.net":
            continue
        low = parsed.path.lower()
        if full == index_url or keyword not in low:
            continue
        if "ecum21" in low or "vatican-ii" in low:
            continue
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def save_url(
    session: requests.Session,
    url: str,
    out_dir: Path,
    author: str,
    category: str,
    doc_type: str,
    stats: ScraperStats,
    *,
    force: bool = False,
    visited: set[str] | None = None,
) -> None:
    if visited is not None:
        if url in visited:
            return
        visited.add(url)

    slug = slugify(urlparse(url).path)
    out_file = out_dir / f"{slug}.json"
    if out_file.exists() and not force:
        stats.skipped += 1
        return

    html, title, blocks = fetch_page(session, url)
    sample_head = " ".join(b["text"] for b in blocks[:5])
    year = extract_year(f"{title} {sample_head}")
    if year and year > 1958:
        stats.skipped += 1
        return

    payload = build_document(
        doc_id=slug,
        title=title,
        author=author,
        year=year,
        era="pre-1914" if (year is None or year <= 1914) else "pre-vatican-ii",
        category=category,
        doc_type=doc_type,
        language="en",
        source_url=url,
        blocks=blocks,
    )
    ok, _ = write_document(out_file, payload)
    if ok:
        stats.saved += 1
        return

    if category == "01_concilios":
        sublinks = expand_council_subpages(url, html)
        if sublinks:
            for sub in sublinks:
                time.sleep(0.4)
                try:
                    save_url(
                        session,
                        sub,
                        out_dir,
                        author,
                        category,
                        doc_type,
                        stats,
                        force=force,
                        visited=visited,
                    )
                except Exception:
                    stats.errors += 1
            return

    stats.rejected += 1


def run(limit: int | None = None, force: bool = False) -> ScraperStats:
    stats = ScraperStats("magisterium")
    session = build_session()
    visited: set[str] = set()
    print("=== Crawling Pre-Vatican II Councils & Papal Documents ===")

    candidates: list[tuple[dict, str]] = []
    for src in INDEX_SOURCES:
        try:
            links = discover_links(session, src["url"], src["category"])
            for url in links:
                candidates.append((src, url))
        except Exception as e:
            stats.errors += 1
            print(f"[ERROR] Index failed {src['url']}: {e}")

    if limit is not None:
        candidates = candidates[:limit]

    for src, url in tqdm(candidates, desc="Magisterium & Councils", unit="doc"):
        out_dir = BASE_CORPUS / src["category"]
        out_dir.mkdir(parents=True, exist_ok=True)
        author = urlparse(src["url"]).path.strip("/")
        try:
            save_url(
                session,
                url,
                out_dir,
                author,
                src["category"],
                src["type"],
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
    parser = argparse.ArgumentParser(description="Scrape pre-Vatican II councils & papal documents")
    parser.add_argument("--limit", type=int, default=None, help="Optional max items (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force)
