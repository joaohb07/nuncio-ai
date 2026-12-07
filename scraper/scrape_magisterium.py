import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from corpus_schema import build_document, clean_text, write_document

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"
HEADERS = {"User-Agent": "NuncioAI-CorpusBuilder/2.1 (Traditional Catholic Research Archive)"}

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


def slugify(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return value[:90] or "document"


def extract_year(text: str) -> int | None:
    years = [int(y) for y in re.findall(r"\b(3\d{2}|[4-9]\d{2}|1\d{3})\b", text)]
    valid = [y for y in years if 300 <= y <= 1958]
    return valid[0] if valid else None


def discover_links(index_url: str, category: str) -> list[str]:
    resp = requests.get(index_url, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    base_prefix = urlparse(index_url).path.rstrip("/")
    links, seen = [], set()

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
    blocks = []

    for el in root.find_all(["h2", "h3", "p", "li"]):
        # Evita re-emitir <p> ou <li> aninhado dentro de outro bloco já capturado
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


def fetch_page(url: str) -> tuple[str, str, list[dict]]:
    resp = requests.get(url, headers=HEADERS, timeout=25)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    title, blocks = extract_blocks(resp.text)
    return resp.text, title, blocks


def expand_trent_subpages(index_url: str, html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        full = urljoin(index_url, a["href"]).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.netloc != "www.papalencyclicals.net":
            continue
        low = parsed.path.lower()
        if full == index_url or "trent" not in low:
            continue
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def save_url(url: str, out_dir: Path, author: str, category: str, doc_type: str, force: bool = False) -> None:
    slug = slugify(urlparse(url).path)
    out_file = out_dir / f"{slug}.json"
    if out_file.exists() and not force:
        return

    html, title, blocks = fetch_page(url)
    sample_head = " ".join(b["text"] for b in blocks[:5])
    year = extract_year(f"{title} {sample_head}")
    if year and year > 1958:
        return

    payload = build_document(
        doc_id=slug,
        title=title,
        author=author,
        year=year,
        era="pre-1914" if (year and year <= 1914) else "pre-vatican-ii",
        category=category,
        doc_type=doc_type,
        language="en",
        source_url=url,
        blocks=blocks,
    )
    ok, reason = write_document(out_file, payload)
    if ok:
        print(f"   [SAVED] {out_file.name} ({payload['total_paragraphs']} blocks, year={year})")
        return

    print(f"   [REJECTED] {out_file.name}: {reason}")
    if category == "01_concilios" and "trent" in url.lower():
        sublinks = expand_trent_subpages(url, html)
        print(f"   [EXPAND] Trento -> {len(sublinks)} subpáginas")
        for sub in sublinks:
            time.sleep(0.8)
            save_url(sub, out_dir, author, category, doc_type, force=force)


def run():
    print("=== Crawling Pre-Vatican II Councils & Papal Documents ===")
    for src in INDEX_SOURCES:
        out_dir = BASE_CORPUS / src["category"]
        out_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n[INDEX] {src['url']}")
        try:
            links = discover_links(src["url"], src["category"])
        except Exception as e:
            print(f"[ERROR] Index failed {src['url']}: {e}")
            continue

        print(f"   Found {len(links)} candidate links")
        author = urlparse(src["url"]).path.strip("/")
        for url in links:
            try:
                save_url(url, out_dir, author, src["category"], src["type"])
                time.sleep(0.8)
            except Exception as e:
                print(f"   [ERROR] {url}: {e}")


if __name__ == "__main__":
    run()