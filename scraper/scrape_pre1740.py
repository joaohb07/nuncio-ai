import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from scrape_magisterium import BASE_CORPUS, HEADERS, discover_links, extract_blocks, extract_year, slugify

ALREADY_CRAWLED = {
    "councils", "pius12", "pius11", "ben15", "pius10", "leo13", "pius09", "greg16", "ben14",
}
POST_1958 = {
    "john23", "paul06", "paul6", "jp1", "jp01", "jp2", "jp02", "ben16", "francis", "leo14",
}


def discover_pope_indexes() -> list[str]:
    resp = requests.get("https://www.papalencyclicals.net/", headers=HEADERS, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    found = []
    seen = set()
    for a in soup.find_all("a", href=True):
        full = urljoin("https://www.papalencyclicals.net/", a["href"]).split("#")[0].rstrip("/")
        parsed = urlparse(full)
        if parsed.netloc != "www.papalencyclicals.net":
            continue
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) != 1:
            continue
        slug = parts[0].lower()
        if slug in ALREADY_CRAWLED or slug in POST_1958:
            continue
        if any(bad in slug for bad in ("about", "contact", "search", "category", "tag", "author", "page", "guide", "document")):
            continue
        if full not in seen:
            seen.add(full)
            found.append(full)
    return found


def run():
    out_dir = BASE_CORPUS / "02_magisterio_papal"
    out_dir.mkdir(parents=True, exist_ok=True)

    indexes = discover_pope_indexes()
    print(f"=== Found {len(indexes)} extra top-level indexes ===")

    for idx_url in indexes:
        print(f"\n[INDEX] {idx_url}")
        try:
            links = discover_links(idx_url, "02_magisterio_papal")
        except Exception as e:
            print(f"   [ERROR] {e}")
            continue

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

                sample = " ".join(b["text"] for b in blocks[:5])
                year = extract_year(f"{title} {sample}")
                if year and year > 1958:
                    continue

                payload = {
                    "id": slug,
                    "title": title,
                    "author": urlparse(idx_url).path.strip("/"),
                    "year": year,
                    "era": "pre-1914",
                    "category": "02_magisterio_papal",
                    "type": "Papal Document",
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
