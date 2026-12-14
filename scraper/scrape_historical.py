import argparse
import time

from tqdm import tqdm

from corpus_schema import build_document, write_document
from scraper_utils import (
    BASE_CORPUS,
    ScraperStats,
    build_session,
    extract_text_from_pdf_bytes,
    save_archive_item,
    slugify,
    text_to_blocks,
)

HISTORICAL_BOOKS = [
    # a. História da Igreja Católica — Philip Hughes
    {
        "kind": "pdf_url",
        "id": "philip-hughes-history-of-the-church-to-eve-of-reformation",
        "url": "http://www.documentacatholicaomnia.eu/03d/sine-data,_Hughes._Philip,_A_History_Of_The_Curch_To_The_Eve_Of_The_Reformation,_EN.pdf",
        "title": "História da Igreja Católica: Da Origem à Véspera da Reforma (A History of the Church)",
        "author": "Philip Hughes",
        "year": 1948,
        "era": "pre-vatican-ii",
        "language": "en",
        "category": "06_historia_da_igreja",
    },
    {
        "kind": "pdf_url",
        "id": "philip-hughes-history-of-church-general-councils",
        "url": "http://www.documentacatholicaomnia.eu/03d/sine-data,_Hughes._Philip,_A_History_Of_Church_Councils._From_325_To_1870,_EN.pdf",
        "title": "História dos Concílios Gerais da Igreja: 325-1870 (History of Church General Councils)",
        "author": "Philip Hughes",
        "year": 1961,
        "era": "pre-vatican-ii",
        "language": "en",
        "category": "06_historia_da_igreja",
    },
    # b. História da Igreja de Cristo — Daniel-Rops (10 volumes em português)
    {
        "kind": "archive_multi",
        "ids": ["3.-a-igreja-das-catedrais-e-das-cruzadas", "daniel-rops-historia-da-igreja-de-cristo"],
        "title": "História da Igreja de Cristo",
        "author": "Henri Daniel-Rops",
        "year": 1954,
        "era": "pre-vatican-ii",
        "language": "pt",
        "category": "06_historia_da_igreja",
    },
    # c. História da Igreja Católica — Ludwig Hertling
    {
        "kind": "archive_single",
        "ids": ["hertling-ludwig.-historia-de-la-iglesia-ocr-1989"],
        "title": "História da Igreja Católica (Historia de la Iglesia)",
        "author": "Ludwig Hertling",
        "year": 1953,
        "era": "pre-vatican-ii",
        "language": "es",
        "category": "06_historia_da_igreja",
    },
    # d. Léon de Poncins (3 livros)
    {
        "kind": "archive_single",
        "ids": [
            "de-poncins-leon-judaism-and-the-vatican",
            "el-judaismo-y-el-vaticano-leon-de-poncins_202601",
            "leon-de-poncins-le-judaisme-et-le-vatican_202502",
        ],
        "title": "Judaísmo e o Vaticano (Judaism and the Vatican)",
        "author": "Léon de Poncins",
        "year": 1967,
        "era": "pre-vatican-ii",
        "language": None,
        "category": "06_historia_da_igreja",
    },
    {
        "kind": "archive_single",
        "ids": [
            "de-poncins-leon-as-forcas-secretas-da-revolucao",
            "leon-de-poncins-the-secret-powers-behind-revolution",
        ],
        "title": "As Forças Secretas da Revolução",
        "author": "Léon de Poncins",
        "year": 1937,
        "era": "pre-vatican-ii",
        "language": None,
        "category": "06_historia_da_igreja",
    },
    {
        "kind": "archive_single",
        "ids": [
            "freemasonry-and-the-vatican",
            "poncins_freemasonryandthevatican_astruggleforrecognition1968",
        ],
        "title": "Maçonaria e Catolicismo (Freemasonry and the Vatican)",
        "author": "Léon de Poncins",
        "year": 1968,
        "era": "pre-vatican-ii",
        "language": None,
        "category": "06_historia_da_igreja",
    },
    # e. Monsenhor Henri Delassus
    {
        "kind": "archive_single",
        "ids": [
            "lamericanismeetlaconjurationantichretiennemonsenhorhenridelassus1898",
            "el-americanismo-y-la-conjuracion-anticristiana-mons.-henri-delassus",
            "lamericanismeet00dela",
        ],
        "title": "O Americanismo e a Conjuração Anticristã",
        "author": "Monsenhor Henri Delassus",
        "year": 1899,
        "era": "pre-1914",
        "language": None,
        "category": "06_historia_da_igreja",
    },
    {
        "kind": "archive_multi",
        "ids": [
            "a-conjuracao-anticrista-monsenhor-henri-delassus",
            "henri-delassus-a-conjuracao-anti-crista",
        ],
        "title": "A Conjuração Anticristã",
        "author": "Monsenhor Henri Delassus",
        "year": 1910,
        "era": "pre-1914",
        "language": "pt",
        "category": "06_historia_da_igreja",
    },
]


def _download_pdf_book(session, spec: dict, force: bool = False) -> tuple[int, int, int]:
    out_dir = BASE_CORPUS / spec["category"]
    out_dir.mkdir(parents=True, exist_ok=True)
    doc_id = slugify(spec["id"], 90)
    out_file = out_dir / f"{doc_id}.json"
    if out_file.exists() and not force:
        return 0, 1, 0

    resp = session.get(spec["url"], timeout=90)
    resp.raise_for_status()
    raw_text = extract_text_from_pdf_bytes(resp.content)
    blocks = text_to_blocks(raw_text)
    payload = build_document(
        doc_id=doc_id,
        title=spec["title"],
        author=spec["author"],
        year=spec["year"],
        era=spec["era"],
        category=spec["category"],
        doc_type="Church History",
        language=spec["language"] or "en",
        source_url=spec["url"],
        blocks=blocks,
    )
    ok, _ = write_document(out_file, payload)
    return (1, 0, 0) if ok else (0, 0, 1)


def run(limit: int | None = None, force: bool = False) -> ScraperStats:
    stats = ScraperStats("historical_books")
    session = build_session()
    print("=== Downloading Historical Catholic Books ===")

    books = HISTORICAL_BOOKS[:limit] if limit is not None else HISTORICAL_BOOKS
    for spec in tqdm(books, desc="Historical Books", unit="work"):
        out_dir = BASE_CORPUS / spec["category"]
        try:
            if spec["kind"] == "pdf_url":
                s, sk, r = _download_pdf_book(session, spec, force=force)
                stats.saved += s
                stats.skipped += sk
                stats.rejected += r
            else:
                multi = spec["kind"] == "archive_multi"
                handled = False
                for ident in spec["ids"]:
                    try:
                        s, sk, r = save_archive_item(
                            session,
                            ident,
                            out_dir=out_dir,
                            category=spec["category"],
                            doc_type="Church History",
                            title=spec["title"],
                            author=spec["author"],
                            year=spec["year"],
                            era=spec["era"],
                            language=spec["language"],
                            multi_volume=multi,
                            force=force,
                        )
                        if s > 0 or sk > 0:
                            stats.saved += s
                            stats.skipped += sk
                            handled = True
                            break
                    except Exception:
                        continue
                if not handled:
                    stats.rejected += 1
                    print(f"[REJECTED] Could not fetch {spec['title']}")
            time.sleep(0.4)
        except Exception as e:
            stats.errors += 1
            print(f"[ERROR] {spec['title']}: {e}")

    print(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download historical Catholic works")
    parser.add_argument("--limit", type=int, default=None, help="Optional max works (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force)
