from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from typing import AsyncIterator
import unicodedata

import httpx
import jwt
from bson import ObjectId
from bson.errors import InvalidId
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pwdlib import PasswordHash
from pydantic import BaseModel
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue

from app.config import (
    CORPUS_DIR,
    JWT_SECRET,
    MONGO_DB,
    MONGO_URI,
    OLLAMA_CHAT_MODEL,
    OLLAMA_EMBED_MODEL,
    OLLAMA_URL,
    QDRANT_COLLECTION,
    QDRANT_URL,
)

MIN_SCORE = 0.55
MAX_PER_FILE = 2
MAX_PER_FILE_MATCHED = 6
MAX_CONTEXT_CHUNKS = 6
NO_CONTEXT_REPLY = "O corpus indexado não traz base suficiente para responder a essa pergunta."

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

AUTHOR_ALIASES = {
    "pio xii": "Pio XII",
    "pio 12": "Pio XII",
    "pio xi": "Pio XI",
    "pio 11": "Pio XI",
    "bento xv": "Bento XV",
    "bento 15": "Bento XV",
    "pio x": "Pio X",
    "pio 10": "Pio X",
    "leao xiii": "Leão XIII",
    "leao 13": "Leão XIII",
    "pio ix": "Pio IX",
    "pio 9": "Pio IX",
    "gregorio xvi": "Gregório XVI",
    "gregorio 16": "Gregório XVI",
    "pio viii": "Pio VIII",
    "pio 8": "Pio VIII",
    "leao xii": "Leão XII",
    "leao 12": "Leão XII",
    "pio vii": "Pio VII",
    "pio 7": "Pio VII",
    "pio vi": "Pio VI",
    "pio 6": "Pio VI",
    "clemente xiv": "Clemente XIV",
    "clemente 14": "Clemente XIV",
    "clemente xiii": "Clemente XIII",
    "clemente 13": "Clemente XIII",
    "bento xiv": "Bento XIV",
    "bento 14": "Bento XIV",
}

SYSTEM_PROMPT = (
    "És o Nuncio AI, assistente de pesquisa sobre o corpus fornecido. "
    "Responde em português apenas com base nos excertos abaixo. "
    "Cada excerto traz no cabeçalho [categoria | título | autor | ano]. "
    "Respeita o autor e o título de cada cabeçalho: não atribuas a um papa o documento de outro, "
    "e se a pergunta indicar o autor errado, corrige com base no cabeçalho. "
    "Quando um documento citar outro papa ou encíclica anterior, distingue quem escreve de quem é citado. "
    "Não inventes datas, factos biográficos ou sessões ausentes dos excertos. "
    "Se os excertos não responderem à pergunta, diz apenas que o corpus indexado não traz base suficiente. "
    "Ao traduzir excertos em inglês, usa: matter=matéria, form=forma, baptism=batismo "
    '("Eu te batizo..."), Council of Trent=Concílio de Trento.'
)

TRANSLATE_PROMPT = (
    "Given the recent chat context (if any) and the user's latest question, rewrite the latest question "
    "into a standalone, concise theological English search query for vector retrieval. "
    "Resolve pronouns (he, him, it, this council, that encyclical) using the chat history. "
    "Use standard English ecclesiastical titles (e.g., First Council of Constantinople, Council of Trent, Rerum Novarum). "
    "Output ONLY the standalone English query, nothing else."
)

app = FastAPI(title="Nuncio AI API")
mongo = AsyncIOMotorClient(MONGO_URI)[MONGO_DB]
qdrant = AsyncQdrantClient(url=QDRANT_URL)
pwd = PasswordHash.recommended()
_corpus_cache: dict[str, tuple[tuple[int, int], dict]] = {}


class AuthIn(BaseModel):
    email: str
    password: str


class ChatIn(BaseModel):
    chat_id: str | None = None
    message: str
    top_k: int = MAX_CONTEXT_CHUNKS


def normalize_text(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()


def format_author(raw: str | None) -> str:
    code = (raw or "").strip()
    if not code:
        return ""
    return AUTHOR_LABELS.get(code.lower(), code)


def parse_oid(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except InvalidId as exc:
        raise HTTPException(400, "Invalid chat_id") from exc


def make_token(user_id: str, email: str) -> str:
    payload = {
        "sub": user_id,
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


async def current_user(authorization: str = Header(...)) -> dict:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing Bearer token")
    try:
        return jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid token") from exc


async def to_search_query(http: httpx.AsyncClient, message: str, history: list[dict]) -> str:
    history_lines = []
    for m in history[-4:]:
        role = "User" if m.get("role") == "user" else "Assistant"
        snippet = (m.get("content") or "")[:350].replace("\n", " ")
        history_lines.append(f"{role}: {snippet}")

    user_prompt = (
        f"Recent conversation:\n" + "\n".join(history_lines) + f"\n\nLatest question: {message}"
        if history_lines
        else f"Latest question: {message}"
    )

    try:
        resp = await http.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": OLLAMA_CHAT_MODEL,
                "messages": [
                    {"role": "system", "content": TRANSLATE_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "options": {"temperature": 0.0, "num_ctx": 1536},
            },
            timeout=30.0,
        )
        resp.raise_for_status()
        translated = resp.json().get("message", {}).get("content", "").strip()
        return translated or message
    except httpx.HTTPError:
        return message


def summarize_corpus_file(path: Path) -> dict:
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    key = str(path)
    cached = _corpus_cache.get(key)
    if cached and cached[0] == sig:
        return cached[1]

    doc = json.loads(path.read_text(encoding="utf-8"))
    raw_content = doc.get("content") if isinstance(doc.get("content"), list) else []
    texts = [
        str(item.get("text", "")).strip() if isinstance(item, dict) else str(item).strip()
        for item in raw_content
    ]
    texts = [t for t in texts if t]
    chars_total = sum(len(t) for t in texts)
    avg_chars = round(chars_total / len(texts), 1) if texts else 0.0
    long_blocks = sum(1 for t in texts if len(t) >= 120)
    healthy = len(texts) >= 3 and chars_total >= 1500 and (avg_chars >= 95 or long_blocks >= 3)

    item = {
        "category": path.parent.name,
        "file": path.name,
        "title": doc.get("title") or path.stem,
        "author": format_author(doc.get("author")),
        "year": doc.get("year"),
        "language": doc.get("language") or "en",
        "source_url": doc.get("source_url") or "",
        "paragraphs": len(texts),
        "chars_total": chars_total,
        "avg_chars": avg_chars,
        "healthy": healthy,
        "preview": texts[:3],
    }
    _corpus_cache[key] = (sig, item)
    return item


def load_corpus_items(refresh: bool = False) -> list[dict]:
    if refresh:
        _corpus_cache.clear()
    root = Path(CORPUS_DIR)
    files = sorted(root.rglob("*.json")) if root.exists() else []
    active_keys = {str(p) for p in files}
    for stale in list(_corpus_cache):
        if stale not in active_keys:
            del _corpus_cache[stale]
    return [summarize_corpus_file(p) for p in files]


def match_documents(texts: list[str], items: list[dict]) -> list[tuple[str, str]]:
    norm_haystack = "  ".join(f" {normalize_text(t)} " for t in texts if t)
    scored: list[tuple[int, str, str]] = []
    for item in items:
        # Remove sufixo de ano/A.D. do título para casar "First Council of Constantinople – 381" com "First Council of Constantinople"
        base_title = re.split(r"\s*[–—-]\s*\d{3,4}.*$", item["title"])[0]
        norm_title = normalize_text(base_title)
        if len(norm_title) < 6:
            continue
        if f" {norm_title} " in norm_haystack:
            scored.append((len(norm_title), item["category"], item["file"]))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [(cat, fname) for _, cat, fname in scored[:3]]


def match_authors(texts: list[str]) -> list[str]:
    norm_haystack = "  ".join(f" {normalize_text(t)} " for t in texts if t)
    hits: list[tuple[int, str]] = []
    seen: set[str] = set()
    for alias, label in sorted(AUTHOR_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if f" {alias} " in norm_haystack and label not in seen:
            seen.add(label)
            hits.append((len(alias), label))
    return [label for _, label in hits[:2]]


def select_hits(
    raw_hits: list,
    limit: int,
    *,
    per_file_cap: int = MAX_PER_FILE,
    min_score: float = MIN_SCORE,
    seen_ids: set | None = None,
    per_file: dict[str, int] | None = None,
) -> list:
    picked = []
    seen = seen_ids if seen_ids is not None else set()
    counts = per_file if per_file is not None else {}
    for h in raw_hits:
        if h.id in seen or h.score < min_score:
            continue
        fname = h.payload["file"]
        if counts.get(fname, 0) >= per_file_cap:
            continue
        counts[fname] = counts.get(fname, 0) + 1
        seen.add(h.id)
        picked.append(h)
        if len(picked) >= limit:
            break
    return picked


async def retrieve_hits(vec: list[float], query_texts: list[str], target_k: int, items: list[dict]) -> list:
    matched_docs = match_documents(query_texts, items)
    picked: list = []
    seen_ids: set = set()
    per_file: dict[str, int] = {}

    if matched_docs:
        doc_filters = [
            Filter(
                must=[
                    FieldCondition(key="category", match=MatchValue(value=cat)),
                    FieldCondition(key="file", match=MatchValue(value=fname)),
                ]
            )
            for cat, fname in matched_docs
        ]
        scoped_raw = (
            await qdrant.query_points(
                collection_name=QDRANT_COLLECTION,
                query=vec,
                query_filter=Filter(should=doc_filters),
                limit=16,
            )
        ).points
        picked.extend(
            select_hits(
                scoped_raw,
                target_k,
                per_file_cap=MAX_PER_FILE_MATCHED,
                min_score=0.45,
                seen_ids=seen_ids,
                per_file=per_file,
            )
        )
        if picked:
            return picked

    matched_authors = match_authors(query_texts)
    if matched_authors:
        author_docs = [
            (item["category"], item["file"])
            for item in items
            if item["author"] in matched_authors
        ]
        if author_docs:
            author_filters = [
                Filter(
                    must=[
                        FieldCondition(key="category", match=MatchValue(value=cat)),
                        FieldCondition(key="file", match=MatchValue(value=fname)),
                    ]
                )
                for cat, fname in author_docs
            ]
            author_raw = (
                await qdrant.query_points(
                    collection_name=QDRANT_COLLECTION,
                    query=vec,
                    query_filter=Filter(should=author_filters),
                    limit=16,
                )
            ).points
            picked.extend(
                select_hits(
                    author_raw,
                    target_k,
                    per_file_cap=3,
                    min_score=0.48,
                    seen_ids=seen_ids,
                    per_file=per_file,
                )
            )

    remaining = target_k - len(picked)
    if remaining > 0:
        open_raw = (
            await qdrant.query_points(
                collection_name=QDRANT_COLLECTION,
                query=vec,
                limit=16,
            )
        ).points
        picked.extend(
            select_hits(
                open_raw,
                remaining,
                per_file_cap=MAX_PER_FILE,
                min_score=MIN_SCORE,
                seen_ids=seen_ids,
                per_file=per_file,
            )
        )

    return picked


def format_excerpt_header(payload: dict, meta_by_file: dict[tuple[str, str], dict]) -> str:
    meta = meta_by_file.get((payload["category"], payload["file"]), {})
    author = payload.get("author") or meta.get("author") or ""
    year = payload.get("year") if payload.get("year") is not None else meta.get("year")
    parts = [payload["category"], payload["title"]]
    if author:
        parts.append(f"autor: {author}")
    if year is not None:
        parts.append(f"ano: {year}")
    return "[" + " | ".join(parts) + "]"


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "model": OLLAMA_CHAT_MODEL}


@app.post("/auth/register")
async def register(body: AuthIn) -> dict:
    email = body.email.strip().lower()
    if await mongo.users.find_one({"email": email}):
        raise HTTPException(409, "Email already registered")
    res = await mongo.users.insert_one({"email": email, "hash": pwd.hash(body.password)})
    return {"token": make_token(str(res.inserted_id), email)}


@app.post("/auth/login")
async def login(body: AuthIn) -> dict:
    email = body.email.strip().lower()
    user = await mongo.users.find_one({"email": email})
    if not user or not pwd.verify(body.password, user["hash"]):
        raise HTTPException(401, "Invalid credentials")
    return {"token": make_token(str(user["_id"]), email)}


@app.get("/corpus")
async def list_corpus(refresh: bool = False, user: dict = Depends(current_user)) -> dict:
    items = load_corpus_items(refresh=refresh)
    return {"total": len(items), "items": items}


@app.get("/chats")
async def list_chats(user: dict = Depends(current_user)) -> list[dict]:
    cursor = mongo.chats.find({"user_id": user["sub"]}, {"messages": 0}).sort("updated_at", -1)
    return [{"id": str(c["_id"]), "title": c["title"]} async for c in cursor]


@app.get("/chats/{chat_id}")
async def get_chat(chat_id: str, user: dict = Depends(current_user)) -> dict:
    cid = parse_oid(chat_id)
    chat = await mongo.chats.find_one({"_id": cid, "user_id": user["sub"]})
    if not chat:
        raise HTTPException(404, "Chat not found")
    return {"id": str(chat["_id"]), "title": chat["title"], "messages": chat["messages"]}


@app.delete("/chats/{chat_id}")
async def delete_chat(chat_id: str, user: dict = Depends(current_user)) -> dict:
    cid = parse_oid(chat_id)
    res = await mongo.chats.delete_one({"_id": cid, "user_id": user["sub"]})
    if res.deleted_count == 0:
        raise HTTPException(404, "Chat not found")
    return {"deleted": True, "id": chat_id}


@app.delete("/chats")
async def delete_all_chats(user: dict = Depends(current_user)) -> dict:
    res = await mongo.chats.delete_many({"user_id": user["sub"]})
    return {"deleted": res.deleted_count}


@app.post("/chat/stream")
async def chat_stream(body: ChatIn, user: dict = Depends(current_user)) -> StreamingResponse:
    now = datetime.now(timezone.utc)
    history: list[dict] = []
    if body.chat_id:
        cid = parse_oid(body.chat_id)
        existing = await mongo.chats.find_one({"_id": cid, "user_id": user["sub"]})
        if not existing:
            raise HTTPException(404, "Chat not found")
        history = existing.get("messages", [])
    else:
        ins = await mongo.chats.insert_one({
            "user_id": user["sub"],
            "title": body.message[:60],
            "messages": [],
            "updated_at": now,
        })
        cid = ins.inserted_id

    async with httpx.AsyncClient(timeout=120.0) as http:
        search_query = await to_search_query(http, body.message, history)
        emb = await http.post(
            f"{OLLAMA_URL}/api/embed",
            json={"model": OLLAMA_EMBED_MODEL, "input": [search_query]},
        )
        emb.raise_for_status()
        vec = emb.json()["embeddings"][0]

    items = load_corpus_items()
    meta_by_file = {(item["category"], item["file"]): item for item in items}
    target_k = min(max(body.top_k, 1), MAX_CONTEXT_CHUNKS)
    hits = await retrieve_hits(vec, [body.message, search_query], target_k, items)

    sources = [
        {
            "title": h.payload["title"],
            "category": h.payload["category"],
            "file": h.payload["file"],
            "author": h.payload.get("author") or meta_by_file.get((h.payload["category"], h.payload["file"]), {}).get("author", ""),
            "year": h.payload.get("year") if h.payload.get("year") is not None else meta_by_file.get((h.payload["category"], h.payload["file"]), {}).get("year"),
            "score": round(h.score, 4),
            "text": h.payload["text"],
        }
        for h in hits
    ]
    context = "\n\n---\n\n".join(
        f"{format_excerpt_header(h.payload, meta_by_file)}\n{h.payload['text']}" for h in hits
    )

    await mongo.chats.update_one(
        {"_id": cid},
        {"$push": {"messages": {"role": "user", "content": body.message}}, "$set": {"updated_at": now}},
    )

    async def generate() -> AsyncIterator[str]:
        yield f"data: {json.dumps({'type': 'meta', 'chat_id': str(cid), 'sources': sources}, ensure_ascii=False)}\n\n"

        if not hits:
            yield f"data: {json.dumps({'type': 'token', 'text': NO_CONTEXT_REPLY}, ensure_ascii=False)}\n\n"
            await mongo.chats.update_one(
                {"_id": cid},
                {
                    "$push": {"messages": {"role": "assistant", "content": NO_CONTEXT_REPLY, "sources": []}},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                },
            )
            yield 'data: {"type": "done"}\n\n'
            return

        full = []
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Fontes:\n{context}\n\nPergunta: {body.message}"},
        ]
        async with httpx.AsyncClient(timeout=None) as http:
            async with http.stream(
                "POST",
                f"{OLLAMA_URL}/api/chat",
                json={
                    "model": OLLAMA_CHAT_MODEL,
                    "messages": messages,
                    "stream": True,
                    "options": {"temperature": 0.1, "num_ctx": 4096},
                },
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    token = json.loads(line).get("message", {}).get("content", "")
                    if token:
                        full.append(token)
                        yield f"data: {json.dumps({'type': 'token', 'text': token}, ensure_ascii=False)}\n\n"

        await mongo.chats.update_one(
            {"_id": cid},
            {
                "$push": {"messages": {"role": "assistant", "content": "".join(full), "sources": sources}},
                "$set": {"updated_at": datetime.now(timezone.utc)},
            },
        )
        yield 'data: {"type": "done"}\n\n'

    return StreamingResponse(generate(), media_type="text/event-stream")