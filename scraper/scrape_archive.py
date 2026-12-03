import json
import time
import requests
from pathlib import Path

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus" / "05_livros_pre_1914"

# Internet Archive queries strictly filtered for traditional Catholic works published prior to 1914 (Pre-WWI)
QUERIES = [
    'mediatype:texts AND (subject:"Catholic Church" OR subject:"Dogmatic theology" OR subject:"Catechisms") AND (language:eng OR language:English) AND year:[1500 TO 1914]',
    'mediatype:texts AND (creator:"Thomas Aquinas" OR creator:"Alphonsus Liguori" OR creator:"Bellarmine" OR creator:"Francis de Sales") AND (language:eng OR language:English) AND year:[1500 TO 1914]',
    'mediatype:texts AND (title:"Catechism of the Council of Trent" OR title:"Baltimore Catechism" OR title:"Catholic Encyclopedia") AND year:[1500 TO 1914]',
]

SEARCH_URL = "https://archive.org/advancedsearch.php"


def search_items(query: str, rows: int = 12) -> list[dict]:
    params = {
        "q": query,
        "fl[]": ["identifier", "title", "creator", "year", "language"],
        "sort[]": "downloads desc",
        "rows": rows,
        "page": 1,
        "output": "json",
    }
    resp = requests.get(SEARCH_URL, params=params, timeout=25)
    resp.raise_for_status()
    return resp.json().get("response", {}).get("docs", [])


def download_best_text(identifier: str, meta: dict):
    meta_url = f"https://archive.org/metadata/{identifier}"
    resp = requests.get(meta_url, timeout=25)
    resp.raise_for_status()
    files = resp.json().get("files", [])

    # Prioritize clean plain-text derivatives (_djvu.txt or .txt) for clean RAG ingestion
    txt_candidates = [
        f["name"]
        for f in files
        if f.get("name", "").endswith(".txt") and not f.get("name", "").endswith("_meta.txt")
    ]
    if not txt_candidates:
        print(f"   [SKIP] No plain-text file available for {identifier}")
        return

    chosen_file = sorted(txt_candidates, key=lambda x: (0 if "_djvu.txt" in x else 1, len(x)))[0]
    download_url = f"https://archive.org/download/{identifier}/{chosen_file}"

    out_txt = BASE_CORPUS / f"{identifier}.txt"
    out_meta = BASE_CORPUS / f"{identifier}.meta.json"

    if out_txt.exists():
        print(f"   [SKIP] Already downloaded: {identifier}")
        return

    print(f"   [DOWNLOAD] {meta.get('title')} ({meta.get('year')}) -> {chosen_file}")
    r = requests.get(download_url, timeout=60)
    r.raise_for_status()

    text_content = r.text.strip()
    if len(text_content) < 2000:
        print(f"   [SKIP] File too short or empty: {identifier}")
        return

    out_txt.write_text(text_content, encoding="utf-8", errors="ignore")
    out_meta.write_text(
        json.dumps(
            {
                "id": identifier,
                "title": meta.get("title", identifier),
                "author": meta.get("creator", "Traditional Catholic Author"),
                "year": meta.get("year", "Pre-1914"),
                "era": "pre-1914",
                "category": "05_livros_pre_1914",
                "language": meta.get("language", "en"),
                "source_url": f"https://archive.org/details/{identifier}",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def run():
    BASE_CORPUS.mkdir(parents=True, exist_ok=True)
    print("=== Searching Pre-1914 Catholic Works on Internet Archive ===")
    seen = set()

    for q in QUERIES:
        print(f"\n[QUERY] {q}")
        docs = search_items(q, rows=12)
        for doc in docs:
            ident = doc.get("identifier")
            if not ident or ident in seen:
                continue
            seen.add(ident)
            try:
                download_best_text(ident, doc)
                time.sleep(1.5)
            except Exception as e:
                print(f"   [ERROR] {ident}: {e}")


if __name__ == "__main__":
    run()
