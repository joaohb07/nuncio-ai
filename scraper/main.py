import argparse
import sys
import time
from pathlib import Path

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from corpus_schema import VALID_CATEGORIES, clean_corpus_directory
import scrape_archive
import scrape_fathers
import scrape_historical
import scrape_magisterium
import scrape_pre1740
import scrape_traditionalcatholic
from scraper_utils import BASE_CORPUS, ScraperStats

SCRAPERS = [
    ("magisterium", scrape_magisterium.run),
    ("pre1740", scrape_pre1740.run),
    ("fathers", scrape_fathers.run),
    ("archive", scrape_archive.run),
    ("historical", scrape_historical.run),
    ("traditionalcatholic", scrape_traditionalcatholic.run),
]


def count_corpus_by_category(base_corpus: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for cat in sorted(VALID_CATEGORIES):
        cat_dir = base_corpus / cat
        counts[cat] = len(list(cat_dir.glob("*.json"))) if cat_dir.exists() else 0
    return counts


def parse_args() -> argparse.Namespace:
    valid_names = [name for name, _ in SCRAPERS]
    parser = argparse.ArgumentParser(
        description="Orchestra a limpeza e população completa do corpus Nuncio AI."
    )
    parser.add_argument(
        "--no-clean",
        action="store_true",
        help="Não deleta os arquivos existentes antes de executar os scrapers.",
    )
    parser.add_argument(
        "--only",
        type=str,
        default=None,
        help=f"Lista separada por vírgula dos scrapers a rodar ({', '.join(valid_names)}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limite opcional de itens por scraper (padrão: sem limite).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Workers concorrentes para traditionalcatholic.co (padrão: 4).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    started = time.monotonic()

    selected_names: set[str] | None = None
    if args.only:
        selected_names = {s.strip().lower() for s in args.only.split(",") if s.strip()}
        known = {name for name, _ in SCRAPERS}
        unknown = selected_names - known
        if unknown:
            print(f"[ERROR] Scrapers desconhecidos em --only: {', '.join(sorted(unknown))}")
            return 2

    if not args.no_clean:
        removed = clean_corpus_directory(BASE_CORPUS)
        print(f"=== Corpus limpo: {removed} arquivo(s) removido(s) de {BASE_CORPUS} ===")
    else:
        for cat in sorted(VALID_CATEGORIES):
            (BASE_CORPUS / cat).mkdir(parents=True, exist_ok=True)
        print(f"=== Execução incremental (mantendo arquivos existentes em {BASE_CORPUS}) ===")

    results: list[ScraperStats] = []
    had_fatal = False

    for name, runner in SCRAPERS:
        if selected_names is not None and name not in selected_names:
            continue
        print(f"\n>>> Iniciando scraper: {name}")
        t0 = time.monotonic()
        try:
            if name == "traditionalcatholic":
                stat = runner(limit=args.limit, force=False, workers=args.workers)
            else:
                stat = runner(limit=args.limit, force=False)
            results.append(stat)
            print(f"<<< Concluído {name} em {time.monotonic() - t0:.1f}s")
        except Exception as exc:
            had_fatal = True
            print(f"[FATAL] Scraper '{name}' falhou: {exc}")
            results.append(ScraperStats(name=name, errors=1))

    elapsed = time.monotonic() - started
    print("\n================ RESUMO FINAL ================")
    for stat in results:
        print(f"  {stat.summary()}")

    counts = count_corpus_by_category(BASE_CORPUS)
    total_files = sum(counts.values())
    print("\nArquivos no corpus por categoria:")
    for cat, count in counts.items():
        print(f"  {cat}: {count}")
    print(f"Total de documentos: {total_files}")
    print(f"Tempo total: {elapsed:.1f}s")
    print("==============================================")
    return 1 if had_fatal else 0


if __name__ == "__main__":
    raise SystemExit(main())
