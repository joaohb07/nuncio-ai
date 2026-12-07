import json
import time
from pathlib import Path

import requests

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"

# Curated Internet Archive identifiers only (no open search noise)
CURATED_ITEMS = [
    {"id": "thecatechismofth00donouoft", "category": "04_catecismos", "title": "Catechism of the Council of Trent", "author": "Roman Catechism (Donovan trans.)", "year": 1829},
    {"id": "catechismexplain00spiruoft", "category": "04_catecismos", "title": "The Catechism Explained", "author": "Fr. Francis Spirago", "year": 1899},
    {"id": "theraccoltaorcol00unknuoft", "category": "05_livros_pre_1914", "title": "The Raccolta", "author": "Sacred Congregation of Indulgences", "year": 1910},
    {"id": "catholiccontrove00sain", "category": "05_livros_pre_1914", "title": "The Catholic Controversy", "author": "St. Francis de Sales", "year": 1909},
    {"id": "IntroductionToTheDevoutLife", "category": "05_livros_pre_1914", "title": "Introduction to the Devout Life", "author": "St. Francis de Sales", "year": 1891},
    {"id": "HumilityOfHeart", "category": "05_livros_pre_1914", "title": "Humility of Heart", "author": "Fr. Cajetan Mary da Bergamo", "year": 1903},
    {"id": "sermonsofstberna00bernuoft", "category": "03_patristica", "title": "Sermons of St. Bernard on Advent and Christmas", "author": "St. Bernard of Clairvaux", "year": 1909},
]


def download_item(item: dict):
    out_dir = BASE_CORPUS / item["category"]
    out_dir.mkdir(parents=True, exist_ok=True)
    ident = item["id"]
    out_txt = out_dir / f"{ident}.txt"
    out_meta = out_dir / f"{ident}.meta.json"

    if out_txt.exists():
        print(f"[SKIP] {ident}")
        return

    meta_resp = requests.get(f"https://archive.org/metadata/{ident}", timeout=25)
    meta_resp.raise_for_status()
    files = meta_resp.json().get("files", [])

    txt_candidates = [
        f["name"]
        for f in files
        if f.get("name", "").endswith(".txt") and not f.get("name", "").endswith("_meta.txt")
    ]
    if not txt_candidates:
        print(f"[SKIP] No .txt for {ident}")
        return

    chosen = sorted(txt_candidates, key=lambda x: (0 if "_djvu.txt" in x else 1, len(x)))[0]
    url = f"https://archive.org/download/{ident}/{chosen}"
    print(f"[DOWNLOAD] {item['title']} -> {chosen}")
    r = requests.get(url, timeout=60)
    r.raise_for_status()

    out_txt.write_text(r.text.strip(), encoding="utf-8", errors="ignore")
    out_meta.write_text(
        json.dumps(
            {
                "id": ident,
                "title": item["title"],
                "author": item["author"],
                "year": item["year"],
                "era": "pre-1914",
                "category": item["category"],
                "language": "en",
                "source_url": f"https://archive.org/details/{ident}",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def run():
    print("=== Downloading Curated Pre-1914 Works ===")
    for item in CURATED_ITEMS:
        try:
            download_item(item)
            time.sleep(1.0)
        except Exception as e:
            print(f"[ERROR] {item['id']}: {e}")


if __name__ == "__main__":
    run()
