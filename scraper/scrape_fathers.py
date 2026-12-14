import argparse
import re
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

from corpus_schema import build_document, clean_text, write_document
from scraper_utils import BASE_CORPUS, ScraperStats, build_session, slugify

ROOT_URL = "https://www.newadvent.org/fathers/"

# Páginas de índice têm 4 dígitos (ex: 0101.htm). Capítulos/obras completas têm 5 ou 6 dígitos (ex: 01011.htm, 110101.htm).
INDEX_RE = re.compile(r"^/fathers/(\d{4})\.htm$", re.IGNORECASE)
CONTENT_RE = re.compile(r"^/fathers/(\d{5,6})\.htm$", re.IGNORECASE)

BOILERPLATE_PHRASES = (
    "about this page",
    "source. translated by",
    "contact information",
    "copyright ©",
    "new advent",
    "encyclopedia",
    "bible",
    "summa",
    "fathers",
    "church fathers",
    "back to",
    "next chapter",
    "previous chapter",
)


def parse_author_from_heading(soup: BeautifulSoup) -> str:
    """Extrai o nome do Padre da Igreja a partir do h1/title do New Advent."""
    h1 = soup.find("h1")
    raw = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw and soup.title:
        raw = clean_text(soup.title.get_text(" ", strip=True))
    raw = re.sub(r"^CHURCH FATHERS:\s*", "", raw, flags=re.IGNORECASE)
    m = re.search(r"\(([^()]+)\)\s*$", raw)
    if m:
        candidate = clean_text(m.group(1))
        if len(candidate) >= 3 and not candidate.lower().startswith("book "):
            return candidate
    return raw or "Church Fathers"


def parse_title(soup: BeautifulSoup, fallback: str) -> str:
    h1 = soup.find("h1")
    raw = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw and soup.title:
        raw = clean_text(soup.title.get_text(" ", strip=True))
    raw = re.sub(r"^CHURCH FATHERS:\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"^NEW ADVENT:\s*", "", raw, flags=re.IGNORECASE)
    return raw or fallback


def discover_patristic_links(session: requests.Session, limit: int | None = None) -> list[tuple[str, str]]:
    """Percorre /fathers/ e os sub-índices de 4 dígitos para mapear todas as obras/capítulos."""
    resp = session.get(ROOT_URL, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    index_pages: list[str] = []
    seen_indexes: set[str] = set()
    content_map: dict[str, str] = {}

    for a in soup.find_all("a", href=True):
        full = urljoin(ROOT_URL, a["href"]).split("#")[0].split("?")[0]
        parsed = urlparse(full)
        if parsed.netloc not in ("www.newadvent.org", "newadvent.org"):
            continue
        if INDEX_RE.match(parsed.path):
            if full not in seen_indexes:
                seen_indexes.add(full)
                index_pages.append(full)
        elif m := CONTENT_RE.match(parsed.path):
            content_map[m.group(1)] = full

    print(f"Found {len(index_pages)} author/work index pages and {len(content_map)} direct works on root")

    for idx_url in tqdm(index_pages, desc="Patristic Indexes", unit="idx"):
        if limit is not None and len(content_map) >= limit:
            break
        try:
            r = session.get(idx_url, timeout=25)
            r.raise_for_status()
            sub_soup = BeautifulSoup(r.text, "lxml")
            for a in sub_soup.find_all("a", href=True):
                full = urljoin(idx_url, a["href"]).split("#")[0].split("?")[0]
                parsed = urlparse(full)
                if parsed.netloc not in ("www.newadvent.org", "newadvent.org"):
                    continue
                if m := CONTENT_RE.match(parsed.path):
                    content_map.setdefault(m.group(1), full)
            time.sleep(0.2)
        except Exception as e:
            print(f"   [WARN] Index {idx_url}: {e}")

    return sorted(content_map.items(), key=lambda kv: kv[0])


def extract_patristic_blocks(html: str, code: str) -> tuple[str, str, list[dict]]:
    soup = BeautifulSoup(html, "lxml")
    title = parse_title(soup, f"Fathers {code}")
    author = parse_author_from_heading(soup)

    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "table"]):
        tag.decompose()

    root = soup.find("div", id="springfield2") or soup.body or soup
    blocks: list[dict] = []

    for el in root.find_all(["h2", "h3", "p"]):
        if el.find_parent("p") is not None:
            continue
        txt = clean_text(el.get_text(" ", strip=True))
        min_len = 20 if el.name in ("h2", "h3") else 45
        if len(txt) < min_len:
            continue
        low = txt.lower()
        if any(phrase in low for phrase in BOILERPLATE_PHRASES):
            continue
        if txt.count(">") >= 2 and len(txt) < 120:
            continue
        blocks.append({"paragraph": len(blocks) + 1, "text": txt})

    return title, author, blocks


def run(limit: int | None = None, force: bool = False) -> ScraperStats:
    stats = ScraperStats("church_fathers")
    out_dir = BASE_CORPUS / "03_patristica"
    out_dir.mkdir(parents=True, exist_ok=True)

    session = build_session("NuncioAI-CorpusBuilder/3.0 (Patristic Research Archive)")
    print("=== Crawling New Advent Church Fathers (Full) ===")
    works = discover_patristic_links(session, limit=limit)
    print(f"Total unique patristic chapters/works discovered: {len(works)}")

    if limit is not None:
        works = works[:limit]
        print(f"Applying limit: processing first {limit} items")

    for code, url in tqdm(works, desc="Church Fathers", unit="work"):
        existing = list(out_dir.glob(f"{code}_*.json"))
        if existing and not force:
            stats.skipped += 1
            continue

        try:
            resp = session.get(url, timeout=25)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding or "utf-8"

            title, author, blocks = extract_patristic_blocks(resp.text, code)
            doc_id = f"{code}_{slugify(title, 80)}"
            out_file = out_dir / f"{doc_id}.json"

            payload = build_document(
                doc_id=doc_id,
                title=title,
                author=author,
                year=None,
                era="patristic",
                category="03_patristica",
                doc_type="Patristic Work",
                language="en",
                source_url=url,
                blocks=blocks,
            )
            ok, _ = write_document(out_file, payload)
            if ok:
                stats.saved += 1
            else:
                stats.rejected += 1

            time.sleep(0.25)
        except Exception:
            stats.errors += 1

    print(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape all New Advent Church Fathers works")
    parser.add_argument("--limit", type=int, default=None, help="Optional max items (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force)
