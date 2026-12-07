import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"
HEADERS = {"User-Agent": "NuncioAI-CorpusBuilder/2.0 (Traditional Catholic Research Archive)"}

# Index pages on papalencyclicals.net (pre-Vatican II: up to Pius XII, 1958)
INDEX_SOURCES = [
    {"category": "01_concilios", "type": "Ecumenical Council", "url": "https://www.papalencyclicals.net/councils"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius12"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius11"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/ben15"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius10"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/leo13"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/pius09"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/greg16"\},
    {"category": "02_magisterio_papal", "type": "Papal Document", "url": "https://www.papalencyclicals.net/ben14"\},
]

SKIP_PATH_PARTS = ("category", "tag", "author", "page", "wp-", "feed", "about", "contact", "search")


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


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
    links = []
    seen = set()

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
        else:
            if not path.startswith(base_prefix + "/"):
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
    idx = 1

    for el in root.find_all(["h2", "h3", "p", "li"]):
        txt = clean_text(el.get_text(" ", strip=True))
        min_len = 25 if el.name in ("h2", "h3", "li") else 35
        if len(txt) < min_len:
            continue
        low = txt.lower()
        if any(s in low for s in ("copyright ©", "all rights reserved", "papal encyclicals online")):
            continue
        blocks.append({"paragraph": idx, "text": txt})
        idx += 1

    return title, blocks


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
        for url in links:
            slug = slugify(urlparse(url).path)
            out_file = out_dir / f"{slug}.json"
            if out_file.exists():
                continue

            try:
                resp = requests.get(url, headers=HEADERS, timeout=25)
                resp.raise_for_status()
                resp.encoding = resp.apparent_encoding or "utf-8"

                title, blocks = extract_blocks(resp.text)
                if len(blocks) < 3:
                    continue

                sample_head = " ".join(b["text"] for b in blocks[:5])
                year = extract_year(f"{title} {sample_head}")
                if year and year > 1958:
                    continue

                payload = {
                    "id": slug,
                    "title": title,
                    "author": urlparse(src["url"]).path.strip("/"),
                    "year": year,
                    "era": "pre-1914" if (year and year <= 1914) else "pre-vatican-ii",
                    "category": src["category"],
                    "type": src["type"],
                    "language": "en",
                    "source_url": url,
                    "total_paragraphs": len(blocks),
                    "content": blocks,
                }
                out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"   [SAVED] {out_file.name} ({len(blocks)} blocks, year={year})")
                time.sleep(0.8)
            except Exception as e:
                print(f"   [ERROR] {url}: {e}")


if __name__ == "__main__":
    run()
