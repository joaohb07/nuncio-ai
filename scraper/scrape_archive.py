import re
import time
from pathlib import Path

import requests

from corpus_schema import build_document, write_document

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"

CATEGORY_TYPES = {
    "03_patristica": "Patristic Work",
    "04_catecismos": "Catechism",
    "05_livros_pre_1914": "Pre-1914 Book",
}

CURATED_ITEMS = [
    {"id": "thecatechismofth00donouoft", "category": "04_catecismos", "title": "Catechism of the Council of Trent", "author": "Roman Catechism (Donovan trans.)", "year": 1829},
    {"id": "catechismexplain00spiruoft", "category": "04_catecismos", "title": "The Catechism Explained", "author": "Fr. Francis Spirago", "year": 1899},
    {"id": "theraccoltaorcol00unknuoft", "category": "05_livros_pre_1914", "title": "The Raccolta", "author": "Sacred Congregation of Indulgences", "year": 1910},
    {"id": "catholiccontrove00sain", "category": "05_livros_pre_1914", "title": "The Catholic Controversy", "author": "St. Francis de Sales", "year": 1909},
    {"id": "IntroductionToTheDevoutLife", "category": "05_livros_pre_1914", "title": "Introduction to the Devout Life", "author": "St. Francis de Sales", "year": 1891},
    {"id": "HumilityOfHeart", "category": "05_livros_pre_1914", "title": "Humility of Heart", "author": "Fr. Cajetan Mary da Bergamo", "year": 1903},
    {"id": "sermonsofstberna00bernuoft", "category": "03_patristica", "title": "Sermons of St. Bernard on Advent and Christmas", "author": "St. Bernard of Clairvaux", "year": 1909},
]


def ocr_text_to_blocks(raw: str) -> list[dict]:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)
    blocks = []
    for chunk in re.split(r"\n\s*\n+", text):
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        # Descarta número solto de página
        lines = [ln for ln in lines if not re.fullmatch(r"\d{1,4}", ln)]
        para = " ".join(lines).strip()
        if len(para) < 40:
            continue
        blocks.append({"paragraph": len(blocks) + 1, "text": para})
    return blocks


def download_item(item: dict):
    out_dir = BASE_CORPUS / item["category"]
    out_dir.mkdir(parents=True, exist_ok=True)
    ident = item["id"]
    out_json = out_dir / f"{ident}.json"

    if out_json.exists():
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

    blocks = ocr_text_to_blocks(r.text)
    payload = build_document(
        doc_id=ident,
        title=item["title"],
        author=item["author"],
        year=item["year"],
        era="pre-1914",
        category=item["category"],
        doc_type=CATEGORY_TYPES[item["category"]],
        language="en",
        source_url=f"https://archive.org/details/{ident}",
        blocks=blocks,
    )
    ok, reason = write_document(out_json, payload)
    status = "SAVED" if ok else f"REJECTED ({reason})"
    print(f"   [{status}] {out_json.name} ({payload['total_paragraphs']} blocks)")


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