import hashlib
import json
from pathlib import Path
import httpx
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from app.config import CORPUS_DIR, OLLAMA_EMBED_MODEL, OLLAMA_URL, QDRANT_COLLECTION, QDRANT_URL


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
    if isinstance(doc.get("paragraphs"), list):
        joined = "\n\n".join(str(p).strip() for p in doc["paragraphs"] if str(p).strip())
        return [(title, c) for c in chunk_text(joined)]
    if isinstance(doc.get("content"), list):
        parts = []
        for item in doc["content"]:
            if isinstance(item, dict) and str(item.get("text", "")).strip():
                parts.append(str(item["text"]).strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return [(title, c) for c in chunk_text("\n\n".join(parts))]
    if isinstance(doc.get("text"), str):
        return [(title, c) for c in chunk_text(doc["text"])]
    if isinstance(doc.get("content"), str):
        return [(title, c) for c in chunk_text(doc["content"])]
    return [(title, c) for c in chunk_text(json.dumps(doc, ensure_ascii=False))]


def embed_batch(client: httpx.Client, texts: list[str]) -> list[list[float]]:
    r = client.post(f"{OLLAMA_URL}/api/embed", json={"model": OLLAMA_EMBED_MODEL, "input": texts}, timeout=120.0)
    r.raise_for_status()
    return r.json()["embeddings"]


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

        total = 0
        for path in files:
            doc = json.loads(path.read_text(encoding="utf-8"))
            category = path.parent.name
            for idx, (title, text) in enumerate(extract_units(doc, path.stem)):
                key = f"{category}/{path.name}:{idx}"
                pid = int(hashlib.blake2b(key.encode(), digest_size=8).hexdigest(), 16)
                batch_texts.append(f"[{category} | {title}]\n\n{text}")
                batch_meta.append({
                    "id": pid,
                    "payload": {
                        "category": category,
                        "file": path.name,
                        "title": title,
                        "chunk_index": idx,
                        "text": text,
                    },
                })
                total += 1
                if len(batch_texts) >= 24:
                    flush()
        flush()
    print(f"Indexed {total} chunks into {QDRANT_COLLECTION}")


if __name__ == "__main__":
    main()