import hashlib
import json
from pathlib import Path

import httpx
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    Range,
    VectorParams,
)

from app.config import CORPUS_DIR, OLLAMA_EMBED_MODEL, OLLAMA_URL, QDRANT_COLLECTION, QDRANT_URL

AUTHOR_LABELS = {
    "pius12": "Pio XII",
    "pius11": "Pio XI",
    "ben15": "Bento XV",
    "pius10": "Pio X",
    "leo13": "Leão XIII",
    "pius09": "Pio IX",
    "greg16": "Gregório XVI",
    "pius08": "Pio VIII",
    "leo12": "Leão XII",
    "pius07": "Pio VII",
    "pius06": "Pio VI",
    "clem14": "Clemente XIV",
    "clem13": "Clemente XIII",
    "ben14": "Bento XIV",
}


def format_author(raw: str | None) -> str:
    code = (raw or "").strip()
    if not code:
        return ""
    return AUTHOR_LABELS.get(code.lower(), code)


def format_year(raw) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def chunk_text(text: str, max_chars: int = 1100, overlap: int = 150) -> list[str]:
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks, buf = [], ""
    for p in paras:
        if len(buf) + len(p) + 2 <= max_chars:
            buf = f"{buf}\n\n{p}".strip()
        else:
            if buf:
                chunks.append(buf)
            tail = buf[-overlap:] if overlap and len(buf) > overlap else ""
            buf = f"{tail}\n\n{p}".strip() if len(p) <= max_chars else p[:max_chars]
    if buf:
        chunks.append(buf)
    return chunks


def extract_units(doc: dict, fallback_title: str) -> list[tuple[str, str]]:
    title = doc.get("title") or fallback_title
    content = doc.get("content")
    if isinstance(content, list):
        parts = [
            str(item.get("text", "")).strip() if isinstance(item, dict) else str(item).strip()
            for item in content
        ]
        parts = [p for p in parts if p]
        return [(title, c) for c in chunk_text("\n\n".join(parts))]
    if isinstance(content, str) and content.strip():
        return [(title, c) for c in chunk_text(content)]
    return [(title, c) for c in chunk_text(json.dumps(doc, ensure_ascii=False))]


def embed_batch(client: httpx.Client, texts: list[str]) -> list[list[float]]:
    r = client.post(
        f"{OLLAMA_URL}/api/embed",
        json={"model": OLLAMA_EMBED_MODEL, "input": texts},
        timeout=120.0,
    )
    r.raise_for_status()
    return r.json()["embeddings"]


def ensure_indexes(qdrant: QdrantClient) -> None:
    qdrant.create_payload_index(QDRANT_COLLECTION, "category", PayloadSchemaType.KEYWORD)
    qdrant.create_payload_index(QDRANT_COLLECTION, "file", PayloadSchemaType.KEYWORD)
    qdrant.create_payload_index(QDRANT_COLLECTION, "author", PayloadSchemaType.KEYWORD)
    qdrant.create_payload_index(QDRANT_COLLECTION, "year", PayloadSchemaType.INTEGER)
    qdrant.create_payload_index(QDRANT_COLLECTION, "chunk_index", PayloadSchemaType.INTEGER)


def delete_stale_chunks(qdrant: QdrantClient, category: str, filename: str, keep_count: int) -> None:
    qdrant.delete(
        collection_name=QDRANT_COLLECTION,
        points_selector=Filter(
            must=[
                FieldCondition(key="category", match=MatchValue(value=category)),
                FieldCondition(key="file", match=MatchValue(value=filename)),
                FieldCondition(key="chunk_index", range=Range(gte=keep_count)),
            ]
        ),
    )


def indexed_files(qdrant: QdrantClient) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    offset = None
    while True:
        points, offset = qdrant.scroll(
            collection_name=QDRANT_COLLECTION,
            limit=256,
            offset=offset,
            with_payload=["category", "file"],
            with_vectors=False,
        )
        for p in points:
            pl = p.payload or {}
            if "category" in pl and "file" in pl:
                found.add((pl["category"], pl["file"]))
        if offset is None:
            break
    return found


def build_embed_header(category: str, title: str, author: str, year: int | None) -> str:
    parts = [category, title]
    if author:
        parts.append(author)
    if year is not None:
        parts.append(str(year))
    return "[" + " | ".join(parts) + "]"


def main() -> None:
    qdrant = QdrantClient(url=QDRANT_URL, timeout=60.0)
    files = sorted(Path(CORPUS_DIR).rglob("*.json"))
    print(f"Found {len(files)} corpus files")

    with httpx.Client() as http:
        probe = embed_batch(http, ["probe"])[0]
        if not qdrant.collection_exists(QDRANT_COLLECTION):
            qdrant.create_collection(
                collection_name=QDRANT_COLLECTION,
                vectors_config=VectorParams(size=len(probe), distance=Distance.COSINE),
            )
        ensure_indexes(qdrant)

        batch_texts, batch_meta = [], []

        def flush() -> None:
            if not batch_texts:
                return
            vectors = embed_batch(http, batch_texts)
            points = [
                PointStruct(id=meta["id"], vector=vec, payload=meta["payload"])
                for meta, vec in zip(batch_meta, vectors)
            ]
            qdrant.upsert(collection_name=QDRANT_COLLECTION, points=points)
            batch_texts.clear()
            batch_meta.clear()

        active_files: set[tuple[str, str]] = set()
        total = 0

        for path in files:
            doc = json.loads(path.read_text(encoding="utf-8"))
            category = path.parent.name
            author = format_author(doc.get("author"))
            year = format_year(doc.get("year"))
            active_files.add((category, path.name))
            units = extract_units(doc, path.stem)

            for idx, (title, text) in enumerate(units):
                key = f"{category}/{path.name}:{idx}"
                pid = int(hashlib.blake2b(key.encode(), digest_size=8).hexdigest(), 16)
                header = build_embed_header(category, title, author, year)
                payload = {
                    "category": category,
                    "file": path.name,
                    "title": title,
                    "author": author,
                    "chunk_index": idx,
                    "text": text,
                }
                if year is not None:
                    payload["year"] = year

                batch_texts.append(f"{header}\n\n{text}")
                batch_meta.append({"id": pid, "payload": payload})
                total += 1
                if len(batch_texts) >= 24:
                    flush()

            flush()
            delete_stale_chunks(qdrant, category, path.name, len(units))

        removed = indexed_files(qdrant) - active_files
        for category, filename in sorted(removed):
            delete_stale_chunks(qdrant, category, filename, 0)
            print(f"Pruned removed file: {category}/{filename}")

    print(f"Indexed {total} chunks into {QDRANT_COLLECTION}")


if __name__ == "__main__":
    main()