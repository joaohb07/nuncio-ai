"""
Nuncio AI — FastAPI Retrieval-Augmented Generation (RAG) Backend.

Handles JWT authentication, persistent chat history in MongoDB, conversational
query contextualization via Ollama, bilingual document/author/category routing,
and streaming SSE responses grounded exclusively in the Qdrant vector corpus.
"""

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

# Minimum cosine similarity threshold for open (unfiltered) vector search
MIN_SCORE = 0.55
# Maximum chunks taken from a single file during open search to preserve source diversity
MAX_PER_FILE = 2
# Maximum chunks taken from a matched file when a specific book/council title is detected
MAX_PER_FILE_MATCHED = 6
# Total context chunks passed into the LLM prompt window
MAX_CONTEXT_CHUNKS = 6
NO_CONTEXT_REPLY = "O corpus indexado não traz base suficiente para responder a essa pergunta."

# Maps raw Papal directory slugs from papalencyclicals.net to readable Portuguese labels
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

# Maps normalized Portuguese/Latin Papal aliases to canonical author labels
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

# Maps normalized category keywords in user queries to corpus directory names
CATEGORY_ALIASES = {
    "concilio": "01_concilios",
    "concilios": "01_concilios",
    "ecumenical council": "01_concilios",
    "magisterio papal": "02_magisterio_papal",
    "enciclica": "02_magisterio_papal",
    "enciclicas": "02_magisterio_papal",
    "patristica": "03_patristica",
    "padres da igreja": "03_patristica",
    "church fathers": "03_patristica",
    "catecismo": "04_catecismos",
    "catecismos": "04_catecismos",
    "livros pre 1914": "05_livros_pre_1914",
    "historia da igreja": "06_historia_da_igreja",
    "church history": "06_historia_da_igreja",
}

# Common Portuguese/English stop words ignored during token-set title matching
TITLE_STOPWORDS = {
    "o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das", "e", "em", "no", "na",
    "sobre", "livro", "obra", "resumo", "fale", "discorra", "explique", "diz", "que", "qual",
    "monsenhor", "padre", "sao", "santo", "santa", "tomo", "vol", "volume", "parte", "livro",
    "the", "of", "and", "to", "in", "on", "for", "with", "by", "from", "book", "part",
    "chapter", "chapters", "decrees", "general", "ecumenical", "ad", "d",
}

# Common spelling/translation variations across ecclesiastical/patristic sources
SPELLING_SYNONYMS = {
    "nicea": "nicaea",
    "chalcedonia": "chalcedon",
    "calcedonia": "chalcedon",
    "constanca": "constance",
    "trento": "trent",
    "efeso": "ephesus",
    "latrao": "lateran",
    "florenca": "florence",
    "basileia": "basel",
    "lyon": "lyons",
    "vaticano": "vatican",
}

SYSTEM_PROMPT = (
    "És o Nuncio AI, assistente de pesquisa estritamente fiel ao corpus fornecido. "
    "Responde em português APENAS com factos explicitamente escritos nos excertos abaixo. "
    "Regras obrigatórias:\n"
    "1. NUNCA uses conhecimento externo nem completes listas ou doutrinas de memória.\n"
    "2. Cada excerto tem o cabeçalho [categoria | título | autor | ano]. "
    "Só atribui uma afirmação a um concílio, papa ou livro se ela estiver num excerto cujo cabeçalho seja exatamente esse documento.\n"
    "3. Ao fazer listas ou enumerar pontos, escreve cada ponto apenas UMA vez, de forma concisa e objetiva, sem repetir itens.\n"
    "4. Se os excertos recuperados não tratarem do documento ou tema perguntado, responde APENAS: "
    '"O corpus indexado não traz base suficiente para responder a essa pergunta."\n'
    "5. Terminologia em português: matter=matéria, form=forma, baptism=batismo, Council of Trent=Concílio de Trento."
)

TRANSLATE_PROMPT = (
    "Given the recent chat context (if any) and the user's latest question, rewrite the latest question "
    "into a standalone, concise English search query for vector retrieval. "
    "Resolve pronouns (he, him, it, this council, that encyclical) using the chat history. "
    "Use standard English ecclesiastical spelling (e.g., First Council of Nicaea, Second Council of Nicaea, "
    "First Council of Constantinople, Second Council of Constantinople, Council of Ephesus, "
    "Council of Chalcedon, Council of Constance, First Vatican Council, Council of Trent). "
    "Output ONLY the standalone English query, nothing else."
)

app = FastAPI(title="Nuncio AI API")
mongo = AsyncIOMotorClient(MONGO_URI)[MONGO_DB]
qdrant = AsyncQdrantClient(url=QDRANT_URL)
pwd = PasswordHash.recommended()

# In-memory file metadata cache keyed by filesystem path -> ((mtime_ns, size), summary_dict)
_corpus_cache: dict[str, tuple[tuple[int, int], dict]] = {}


class AuthIn(BaseModel):
    """Request payload for user registration and login."""

    email: str
    password: str


class ChatIn(BaseModel):
    """Request payload for streaming RAG chat completions."""

    chat_id: str | None = None
    message: str
    top_k: int = MAX_CONTEXT_CHUNKS


def normalize_text(value: str) -> str:
    """Fold Unicode accents to ASCII, lowercase, collapse compound 'anti-' prefixes, and normalize spellings."""
    folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    folded = re.sub(r"\banti[- ]+", "anti", folded)
    cleaned = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    tokens = [SPELLING_SYNONYMS.get(tok, tok) for tok in cleaned.split()]
    return " ".join(tokens)


def format_author(raw: str | None) -> str:
    """Convert raw Papal directory codes into human-readable names while preserving full author strings."""
    code = (raw or "").strip()
    if not code:
        return ""
    return AUTHOR_LABELS.get(code.lower(), code)


def parse_oid(value: str) -> ObjectId:
    """Validate and parse a MongoDB ObjectId string, raising HTTP 400 on malformed IDs."""
    try:
        return ObjectId(value)
    except InvalidId as exc:
        raise HTTPException(400, "Invalid chat_id") from exc


def make_token(user_id: str, email: str) -> str:
    """Generate a signed HS256 JWT valid for 7 days."""
    payload = {
        "sub": user_id,
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


async def current_user(authorization: str = Header(...)) -> dict:
    """FastAPI dependency that extracts and verifies the Bearer JWT from the Authorization header."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing Bearer token")
    try:
        return jwt.decode(authorization[7:], JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid token") from exc


async def to_search_query(http: httpx.AsyncClient, message: str, history: list[dict]) -> str:
    """
    Rewrite the user's latest message into a standalone English retrieval query
    using the last 4 chat messages to resolve coreferences and pronouns.
    """
    history_lines = []
    for m in history[-4:]:
        role = "User" if m.get("role") == "user" else "Assistant"
        snippet = (m.get("content") or "")[:350].replace("\n", " ")
        history_lines.append(f"{role}: {snippet}")

    user_prompt = (
        "Recent conversation:\n" + "\n".join(history_lines) + f"\n\nLatest question: {message}"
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
    """Read a corpus JSON file (with mtime/size caching) and compute health and preview metrics."""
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
    """Scan CORPUS_DIR for all JSON documents, pruning stale entries from the metadata cache."""
    if refresh:
        _corpus_cache.clear()
    root = Path(CORPUS_DIR)
    files = sorted(root.rglob("*.json")) if root.exists() else []
    active_keys = {str(p) for p in files}
    for stale in list(_corpus_cache):
        if stale not in active_keys:
            del _corpus_cache[stale]
    return [summarize_corpus_file(p) for p in files]


def _strip_dates(text: str) -> str:
    """Remove trailing or inline council years/ranges like '1414-18', ': 787 A.D.', or '– 381'."""
    cleaned = re.sub(
        r"[:–—-]?\s*\b\d{3,4}(?:\s*[-–—]\s*\d{2,4})?\s*(?:a\.?d\.?)?\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", cleaned).strip()


def title_variants(raw_title: str) -> list[str]:
    """
    Generate normalized candidate title strings from compound, bilingual, parenthetical,
    and date-suffixed titles (e.g.,
      'A Conjuração Anticristã — A Conjuração Anticristã - Monsenhor Henri Delassus Tomo I',
      'Judaísmo e o Vaticano (Judaism and the Vatican)',
      'Council of Constance 1414-18'
    ).
    """
    base = _strip_dates(raw_title)
    variants: list[str] = [base]

    # Split bilingual titles: "Portuguese Title (English Title)"
    m = re.match(r"^(.+?)\s*\(([^()]{4,})\)\s*$", base)
    if m:
        variants.append(m.group(1).strip())
        variants.append(m.group(2).strip())

    # Split multi-part titles separated by em-dash, en-dash, hyphen, or colon
    # e.g., "A Conjuração Anticristã — A Conjuração Anticristã - Monsenhor Henri Delassus Tomo I"
    for part in re.split(r"\s*[—–:]\s*|\s+-\s+", base):
        part = part.strip()
        if len(part) >= 6:
            variants.append(part)

    seen: set[str] = set()
    out: list[str] = []
    for v in variants:
        norm = normalize_text(v)
        if len(norm) >= 5 and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _significant_tokens(norm_text: str) -> set[str]:
    """Extract content-bearing tokens (excluding stop words and 1-char noise) for fuzzy title matching."""
    return {tok for tok in norm_text.split() if len(tok) >= 2 and tok not in TITLE_STOPWORDS}


def _augment_query_aliases(texts: list[str]) -> list[str]:
    """
    Inject disambiguated English council names when a user asks about an ecumenical council
    without specifying an ordinal (e.g., 'concílio de niceia' -> 'First Council of Nicaea').
    """
    augmented = list(texts)
    norm_all = " ".join(normalize_text(t) for t in texts if t)
    if "nicaea" in norm_all and not any(w in norm_all for w in ("second", "segundo", "787")):
        augmented.append("First Council of Nicaea")
    if "constantinople" in norm_all and not any(
        w in norm_all for w in ("second", "segundo", "third", "terceiro", "fourth", "quarto", "553", "680", "869")
    ):
        augmented.append("First Council of Constantinople")
    return augmented


def match_documents(texts: list[str], items: list[dict]) -> list[tuple[str, str]]:
    """
    Match explicit document titles mentioned in either the raw user prompt or the
    translated English search query using:
      1. Exact normalized phrase containment against any title segment/variant.
      2. Token-set overlap (>= 75% of a title variant's content words, minimum 2 words).
    """
    search_texts = _augment_query_aliases(texts)
    norm_haystack = "  ".join(f" {normalize_text(t)} " for t in search_texts if t)
    haystack_tokens = _significant_tokens(norm_haystack)

    scored: list[tuple[float, str, str]] = []
    seen_files: set[tuple[str, str]] = set()

    for item in items:
        key = (item["category"], item["file"])
        if key in seen_files:
            continue

        best_score = 0.0
        for norm_title in title_variants(item["title"]):
            # 1. Exact phrase match on any segment (e.g., "a conjuracao anticrista" or "judaismo e o vatican")
            if f" {norm_title} " in norm_haystack:
                best_score = max(best_score, float(len(norm_title) + 200))
                continue

            # 2. Token-set overlap for titles with minor word omissions/reordering
            sig = _significant_tokens(norm_title)
            if len(sig) >= 2:
                overlap = len(sig & haystack_tokens)
                ratio = overlap / len(sig)
                if overlap >= 2 and ratio >= 0.75:
                    best_score = max(best_score, ratio * 100.0 + len(norm_title))

        if best_score > 0:
            seen_files.add(key)
            scored.append((best_score, item["category"], item["file"]))

    scored.sort(key=lambda x: x[0], reverse=True)
    # Allow up to 4 files so multi-volume works (e.g., Tomo I, II, III) are all included
    return [(cat, fname) for _, cat, fname in scored[:4]]


def match_authors(texts: list[str], items: list[dict]) -> list[str]:
    """Detect canonical Papal author names or book authors referenced in the query."""
    norm_haystack = "  ".join(f" {normalize_text(t)} " for t in texts if t)
    hits: list[tuple[int, str]] = []
    seen: set[str] = set()

    for alias, label in sorted(AUTHOR_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if f" {alias} " in norm_haystack and label not in seen:
            seen.add(label)
            hits.append((len(alias), label))

    for item in items:
        author = (item.get("author") or "").strip()
        if not author or author in seen:
            continue
        norm_author = normalize_text(author)
        if len(norm_author) >= 6 and f" {norm_author} " in norm_haystack:
            seen.add(author)
            hits.append((len(norm_author), author))

    hits.sort(key=lambda x: x[0], reverse=True)
    return [label for _, label in hits[:2]]


def match_categories(texts: list[str]) -> list[str]:
    """Detect explicit corpus category hints (e.g., 'história da Igreja', 'patrística') in the query."""
    norm_haystack = "  ".join(f" {normalize_text(t)} " for t in texts if t)
    cats: list[str] = []
    for alias, cat in sorted(CATEGORY_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if f" {alias} " in norm_haystack and cat not in cats:
            cats.append(cat)
    return cats[:2]


def select_hits(
    raw_hits: list,
    limit: int,
    *,
    per_file_cap: int = MAX_PER_FILE,
    min_score: float = MIN_SCORE,
    seen_ids: set | None = None,
    per_file: dict[str, int] | None = None,
) -> list:
    """Filter Qdrant scored points by similarity threshold, deduplication, and per-file caps."""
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


async def retrieve_hits(
    vectors: list[list[float]],
    query_texts: list[str],
    target_k: int,
    items: list[dict],
) -> list:
    """
    Cascading bilingual vector retrieval:
      1. Exact/token-matched document filter (across EN and PT query embeddings).
      2. Author-scoped filter when a specific Pope or treatise author is mentioned.
      3. Category-scoped filter when a corpus section (e.g., 'história da Igreja') is named.
      4. Open corpus-wide semantic search as fallback.
    """
    primary_vec = vectors[0]
    matched_docs = match_documents(query_texts, items)
    picked: list = []
    seen_ids: set = set()
    per_file: dict[str, int] = {}

    # Stage 1: Scoped to explicitly named document(s)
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
        scoped_raw = []
        for vec in vectors:
            res = await qdrant.query_points(
                collection_name=QDRANT_COLLECTION,
                query=vec,
                query_filter=Filter(should=doc_filters),
                limit=16,
            )
            scoped_raw.extend(res.points)
        scoped_raw.sort(key=lambda p: p.score, reverse=True)

        # Balance chunks across multi-volume matched works (e.g., Tomo I, II, III)
        per_doc_cap = MAX_PER_FILE_MATCHED if len(matched_docs) == 1 else max(2, target_k // len(matched_docs))
        picked.extend(
            select_hits(
                scoped_raw,
                target_k,
                per_file_cap=per_doc_cap,
                min_score=0.35,
                seen_ids=seen_ids,
                per_file=per_file,
            )
        )
        if picked:
            return picked

    # Stage 2: Scoped to explicitly named Papal or treatise author(s)
    matched_authors = match_authors(query_texts, items)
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
            author_raw = []
            for vec in vectors:
                res = await qdrant.query_points(
                    collection_name=QDRANT_COLLECTION,
                    query=vec,
                    query_filter=Filter(should=author_filters),
                    limit=16,
                )
                author_raw.extend(res.points)
            author_raw.sort(key=lambda p: p.score, reverse=True)

            picked.extend(
                select_hits(
                    author_raw,
                    target_k,
                    per_file_cap=4,
                    min_score=0.40,
                    seen_ids=seen_ids,
                    per_file=per_file,
                )
            )
            if picked:
                return picked

    # Stage 3: Scoped to explicitly named corpus category (e.g., 06_historia_da_igreja)
    remaining = target_k - len(picked)
    matched_cats = match_categories(query_texts)
    if remaining > 0 and matched_cats:
        cat_filters = [
            FieldCondition(key="category", match=MatchValue(value=cat))
            for cat in matched_cats
        ]
        cat_raw = (
            await qdrant.query_points(
                collection_name=QDRANT_COLLECTION,
                query=primary_vec,
                query_filter=Filter(should=cat_filters),
                limit=16,
            )
        ).points
        picked.extend(
            select_hits(
                cat_raw,
                remaining,
                per_file_cap=3,
                min_score=0.45,
                seen_ids=seen_ids,
                per_file=per_file,
            )
        )

    # Stage 4: Open corpus-wide semantic fallback
    remaining = target_k - len(picked)
    if remaining > 0:
        open_raw = (
            await qdrant.query_points(
                collection_name=QDRANT_COLLECTION,
                query=primary_vec,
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
    """Build the bracketed metadata header prepended to each retrieved chunk in the LLM prompt."""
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
    """Lightweight liveness check reporting the active Ollama chat model."""
    return {"status": "ok", "model": OLLAMA_CHAT_MODEL}


@app.post("/auth/register")
async def register(body: AuthIn) -> dict:
    """Register a new user account with Argon2 password hashing and return a JWT."""
    email = body.email.strip().lower()
    if await mongo.users.find_one({"email": email}):
        raise HTTPException(409, "Email already registered")
    res = await mongo.users.insert_one({"email": email, "hash": pwd.hash(body.password)})
    return {"token": make_token(str(res.inserted_id), email)}


@app.post("/auth/login")
async def login(body: AuthIn) -> dict:
    """Authenticate an existing user and return a signed JWT."""
    email = body.email.strip().lower()
    user = await mongo.users.find_one({"email": email})
    if not user or not pwd.verify(body.password, user["hash"]):
        raise HTTPException(401, "Invalid credentials")
    return {"token": make_token(str(user["_id"]), email)}


@app.get("/corpus")
async def list_corpus(refresh: bool = False, user: dict = Depends(current_user)) -> dict:
    """Return all indexed corpus documents along with paragraph counts and health flags."""
    items = load_corpus_items(refresh=refresh)
    return {"total": len(items), "items": items}


@app.get("/chats")
async def list_chats(user: dict = Depends(current_user)) -> list[dict]:
    """List all chat sessions belonging to the authenticated user, ordered by most recently updated."""
    cursor = mongo.chats.find({"user_id": user["sub"]}, {"messages": 0}).sort("updated_at", -1)
    return [{"id": str(c["_id"]), "title": c["title"]} async for c in cursor]


@app.get("/chats/{chat_id}")
async def get_chat(chat_id: str, user: dict = Depends(current_user)) -> dict:
    """Fetch full message history and cited sources for a single chat session."""
    cid = parse_oid(chat_id)
    chat = await mongo.chats.find_one({"_id": cid, "user_id": user["sub"]})
    if not chat:
        raise HTTPException(404, "Chat not found")
    return {"id": str(chat["_id"]), "title": chat["title"], "messages": chat["messages"]}


@app.delete("/chats/{chat_id}")
async def delete_chat(chat_id: str, user: dict = Depends(current_user)) -> dict:
    """Delete a single chat session owned by the authenticated user."""
    cid = parse_oid(chat_id)
    res = await mongo.chats.delete_one({"_id": cid, "user_id": user["sub"]})
    if res.deleted_count == 0:
        raise HTTPException(404, "Chat not found")
    return {"deleted": True, "id": chat_id}


@app.delete("/chats")
async def delete_all_chats(user: dict = Depends(current_user)) -> dict:
    """Delete all chat sessions owned by the authenticated user."""
    res = await mongo.chats.delete_many({"user_id": user["sub"]})
    return {"deleted": res.deleted_count}


@app.post("/chat/stream")
async def chat_stream(body: ChatIn, user: dict = Depends(current_user)) -> StreamingResponse:
    """
    Execute the end-to-end RAG pipeline and stream tokens via Server-Sent Events (SSE):
      1. Load or create the MongoDB chat document.
      2. Contextualize and translate the user's question into an English vector query.
      3. Embed both the English search query and raw Portuguese query via Ollama.
      4. Retrieve scoped chunks from Qdrant and stream grounded Portuguese tokens.
    """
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
        embed_inputs = [search_query]
        if search_query.strip().lower() != body.message.strip().lower():
            embed_inputs.append(body.message.strip())

        emb = await http.post(
            f"{OLLAMA_URL}/api/embed",
            json={"model": OLLAMA_EMBED_MODEL, "input": embed_inputs},
        )
        emb.raise_for_status()
        vectors = emb.json()["embeddings"]

    items = load_corpus_items()
    meta_by_file = {(item["category"], item["file"]): item for item in items}
    target_k = min(max(body.top_k, 1), MAX_CONTEXT_CHUNKS)
    hits = await retrieve_hits(vectors, [body.message, search_query], target_k, items)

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
                    "options": {
                        "temperature": 0.0,
                        "top_p": 0.85,
                        "repeat_penalty": 1.2,
                        "num_ctx": 4096,
                    },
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