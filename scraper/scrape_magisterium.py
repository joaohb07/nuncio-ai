import re
import json
import time
import requests
from bs4 import BeautifulSoup
from pathlib import Path

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"

# Curated catalog of pre-Vatican II / pre-WWI Papal and Conciliar documents (English)
DOCUMENTS = [
    # --- PAPAL MAGISTERIUM ---
    {
        "id": "leo-xiii-aeterni-patris-1879",
        "title": "Aeterni Patris (On the Restoration of Christian Philosophy)",
        "author": "Pope Leo XIII",
        "year": 1879,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/leo-xiii/en/encyclicals/documents/hf_l-xiii_enc_04081879_aeterni-patris.html",
    },
    {
        "id": "leo-xiii-rerum-novarum-1891",
        "title": "Rerum Novarum (On Capital and Labor)",
        "author": "Pope Leo XIII",
        "year": 1891,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/leo-xiii/en/encyclicals/documents/hf_l-xiii_enc_15051891_rerum-novarum.html",
    },
    {
        "id": "leo-xiii-providentissimus-deus-1893",
        "title": "Providentissimus Deus (On the Study of Holy Scripture)",
        "author": "Pope Leo XIII",
        "year": 1893,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/leo-xiii/en/encyclicals/documents/hf_l-xiii_enc_18111893_providentissimus-deus.html",
    },
    {
        "id": "leo-xiii-satis-cognitum-1896",
        "title": "Satis Cognitum (On the Unity of the Church)",
        "author": "Pope Leo XIII",
        "year": 1896,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/leo-xiii/en/encyclicals/documents/hf_l-xiii_enc_29061896_satis-cognitum.html",
    },
    {
        "id": "leo-xiii-testem-benevolentiae-1899",
        "title": "Testem Benevolentiae Nostrae (Concerning New Opinions, Virtue, Nature and Grace)",
        "author": "Pope Leo XIII",
        "year": 1899,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Apostolic Letter",
        "language": "en",
        "url": "https://www.papalencyclicals.net/leo13/l13teste.htm",
    },
    {
        "id": "pius-x-pascendi-1907",
        "title": "Pascendi Dominici Gregis (On the Doctrines of the Modernists)",
        "author": "Pope St. Pius X",
        "year": 1907,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/pius-x/en/encyclicals/documents/hf_p-x_enc_19070908_pascendi-dominici-gregis.html",
    },
    {
        "id": "pius-x-vehementer-nos-1906",
        "title": "Vehementer Nos (On the French Law of Separation)",
        "author": "Pope St. Pius X",
        "year": 1906,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.vatican.va/content/pius-x/en/encyclicals/documents/hf_p-x_enc_11021906_vehementer-nos.html",
    },
    {
        "id": "pius-x-lamentabili-sane-1907",
        "title": "Lamentabili Sane (Syllabus Condemning the Errors of the Modernists)",
        "author": "Pope St. Pius X",
        "year": 1907,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Decree",
        "language": "en",
        "url": "https://www.papalencyclicals.net/pius10/p10lamen.htm",
    },
    {
        "id": "pius-ix-quanta-cura-1864",
        "title": "Quanta Cura & Syllabus of Errors",
        "author": "Pope Blessed Pius IX",
        "year": 1864,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.papalencyclicals.net/pius09/p9quanta.htm",
    },
    {
        "id": "gregory-xvi-mirari-vos-1832",
        "title": "Mirari Vos (On Liberalism and Religious Indifferentism)",
        "author": "Pope Gregory XVI",
        "year": 1832,
        "era": "pre-1914",
        "category": "02_magisterio_papal",
        "type": "Encyclical",
        "language": "en",
        "url": "https://www.papalencyclicals.net/greg16/g16mirar.htm",
    },
    # --- ECUMENICAL COUNCILS ---
    {
        "id": "council-vatican-i-1870",
        "title": "First Vatican Council (Dei Filius & Pastor Aeternus)",
        "author": "First Ecumenical Council of the Vatican",
        "year": 1870,
        "era": "pre-1914",
        "category": "01_concilios",
        "type": "Ecumenical Council",
        "language": "en",
        "url": "https://www.papalencyclicals.net/councils/ecum20.htm",
    },
    {
        "id": "council-trent-1563",
        "title": "Council of Trent (Dogmatic Canons and Decrees)",
        "author": "Ecumenical Council of Trent",
        "year": 1563,
        "era": "pre-1914",
        "category": "01_concilios",
        "type": "Ecumenical Council",
        "language": "en",
        "url": "https://www.papalencyclicals.net/councils/trent.htm",
    },
]

HEADERS = {
    "User-Agent": "NuncioAI-CorpusBuilder/1.0 (Traditional Catholic Research Archive)"
}


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def extract_paragraphs(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "table"]):
        tag.decompose()

    paragraphs = []
    idx = 1
    for p in soup.find_all("p"):
        txt = clean_text(p.get_text(" ", strip=True))
        if len(txt) < 60:
            continue
        if any(
            skip in txt.lower()
            for skip in ["copyright ©", "libreria editrice vaticana", "all rights reserved"]
        ):
            continue
        paragraphs.append({"paragraph": idx, "text": txt})
        idx += 1
    return paragraphs


def run():
    print("=== Starting Magisterium & Councils Corpus Collection ===")
    for doc in DOCUMENTS:
        out_dir = BASE_CORPUS / doc["category"]
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{doc['id']}.json"

        if out_file.exists():
            print(f"[SKIP] Already exists: {out_file.name}")
            continue

        print(f"[FETCH] {doc['title']} ({doc['year']})...")
        try:
            resp = requests.get(doc["url"], headers=HEADERS, timeout=25)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding or "utf-8"

            paragraphs = extract_paragraphs(resp.text)
            if not paragraphs:
                print(f"[WARN] No valid paragraphs extracted from {doc['url']}")
                continue

            payload = {
                "id": doc["id"],
                "title": doc["title"],
                "author": doc["author"],
                "year": doc["year"],
                "era": doc["era"],
                "category": doc["category"],
                "type": doc["type"],
                "language": doc["language"],
                "source_url": doc["url"],
                "total_paragraphs": len(paragraphs),
                "content": paragraphs,
            }

            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)

            print(f"   -> Saved: {out_file.name} ({len(paragraphs)} paragraphs)")
            time.sleep(1.5)
        except Exception as e:
            print(f"[ERROR] Failed on {doc['id']}: {e}")


if __name__ == "__main__":
    run()
