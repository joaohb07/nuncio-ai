import argparse
import time

from tqdm import tqdm

from scraper_utils import BASE_CORPUS, ScraperStats, build_session, save_archive_item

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


def run(limit: int | None = None, force: bool = False) -> ScraperStats:
    stats = ScraperStats("archive_curated")
    session = build_session()
    print("=== Downloading Curated Pre-1914 Works ===")

    items = CURATED_ITEMS[:limit] if limit is not None else CURATED_ITEMS
    for item in tqdm(items, desc="Curated Archive.org", unit="book"):
        out_dir = BASE_CORPUS / item["category"]
        try:
            saved, skipped, rejected = save_archive_item(
                session,
                item["id"],
                out_dir=out_dir,
                category=item["category"],
                doc_type=CATEGORY_TYPES[item["category"]],
                title=item["title"],
                author=item["author"],
                year=item["year"],
                era="pre-1914",
                language="en",
                force=force,
            )
            stats.saved += saved
            stats.skipped += skipped
            stats.rejected += rejected
            time.sleep(0.5)
        except Exception as e:
            stats.errors += 1
            print(f"[ERROR] {item['id']}: {e}")

    print(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download curated pre-1914 works from Archive.org")
    parser.add_argument("--limit", type=int, default=None, help="Optional max items (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force)
