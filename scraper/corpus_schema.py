import json
import re
from pathlib import Path

VALID_CATEGORIES = {
    "01_concilios",
    "02_magisterio_papal",
    "03_patristica",
    "04_catecismos",
    "05_livros_pre_1914",
    "06_historia_da_igreja",
}


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def dedupe_blocks(blocks: list[dict]) -> list[dict]:
    """Remove duplicatas exatas e fragmentos curtos já contidos no bloco anterior."""
    out: list[dict] = []
    seen: set[str] = set()
    prev = ""
    for b in blocks:
        txt = clean_text(b["text"])
        if not txt or txt in seen:
            continue
        if len(txt) < 220 and prev and txt in prev:
            continue
        seen.add(txt)
        out.append({"paragraph": len(out) + 1, "text": txt})
        prev = txt
    return out


def assess_quality(blocks: list[dict]) -> tuple[bool, str]:
    if len(blocks) < 3:
        return False, f"poucos blocos ({len(blocks)})"
    lengths = [len(b["text"]) for b in blocks]
    total = sum(lengths)
    avg = total / len(lengths)
    long_blocks = sum(1 for n in lengths if n >= 120)
    if total < 1500 or (avg < 95 and long_blocks < 3):
        return False, f"parece índice (total={total}, avg={avg:.0f}, long={long_blocks})"
    return True, "ok"


def build_document(
    *,
    doc_id: str,
    title: str,
    author: str,
    year: int | None,
    era: str,
    category: str,
    doc_type: str,
    language: str,
    source_url: str,
    blocks: list[dict],
) -> dict:
    if category not in VALID_CATEGORIES:
        raise ValueError(f"Categoria inválida: {category}")
    cleaned = dedupe_blocks(blocks)
    return {
        "id": doc_id,
        "title": clean_text(title) or "Untitled",
        "author": clean_text(author) or "unknown",
        "year": year,
        "era": era,
        "category": category,
        "type": doc_type,
        "language": language,
        "source_url": source_url,
        "total_paragraphs": len(cleaned),
        "content": cleaned,
    }


def write_document(path: Path, payload: dict) -> tuple[bool, str]:
    ok, reason = assess_quality(payload["content"])
    if not ok:
        return False, reason
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return True, reason


def clean_corpus_directory(base_corpus: Path) -> int:
    """Remove todos os ficheiros gerados em data/corpus, preservando .gitkeep."""
    removed = 0
    if base_corpus.exists():
        for item in base_corpus.rglob("*"):
            if item.is_file() and item.name != ".gitkeep":
                item.unlink()
                removed += 1
        # Remove subdiretórios vazios extras que não sejam categorias válidas
        for subdir in sorted(base_corpus.iterdir(), reverse=True):
            if subdir.is_dir() and subdir.name not in VALID_CATEGORIES:
                try:
                    subdir.rmdir()
                except OSError:
                    pass
    for cat in sorted(VALID_CATEGORIES):
        (base_corpus / cat).mkdir(parents=True, exist_ok=True)
    return removed
