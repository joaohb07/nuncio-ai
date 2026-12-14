from dataclasses import dataclass
import io
import re
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from corpus_schema import assess_quality, build_document, clean_text, write_document

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; NuncioAI-CorpusBuilder/3.0; +https://github.com/nuncio-ai)"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,pt;q=0.8,es;q=0.7,fr;q=0.6",
}

LANG_MAP = {
    "pt": "pt",
    "por": "pt",
    "portuguese": "pt",
    "português": "pt",
    "en": "en",
    "eng": "en",
    "english": "en",
    "es": "es",
    "spa": "es",
    "spanish": "es",
    "español": "es",
    "fr": "fr",
    "fre": "fr",
    "fra": "fr",
    "french": "fr",
    "français": "fr",
    "la": "la",
    "lat": "la",
    "latin": "la",
    "de": "de",
    "ger": "de",
    "deu": "de",
    "german": "de",
    "it": "it",
    "ita": "it",
    "italian": "it",
}

STOPWORDS_BY_LANG = {
    "pt": (" que ", " não ", " para ", " com ", " uma ", " dos ", " das ", " igreja ", " pela ", " pelo ", " são "),
    "es": (" que ", " los ", " las ", " para ", " con ", " una ", " del ", " iglesia ", " por ", " como ", " más "),
    "fr": (" que ", " les ", " des ", " pour ", " dans ", " une ", " est ", " qui ", " sur ", " avec ", " église "),
    "en": (" the ", " and ", " that ", " with ", " for ", " this ", " from ", " which ", " church ", " was ", " are "),
    "la": (" quod ", " autem ", " enim ", " ecclesia ", " dominus ", " sancti ", " christi ", " atque ", " cum ", " non "),
}


@dataclass
class ScraperStats:
    name: str
    saved: int = 0
    skipped: int = 0
    rejected: int = 0
    errors: int = 0

    def summary(self) -> str:
        return (
            f"[{self.name}] saved={self.saved}, skipped={self.skipped}, "
            f"rejected={self.rejected}, errors={self.errors}"
        )


def build_session(
    user_agent: str = DEFAULT_USER_AGENT,
    retries: int = 3,
    backoff: float = 1.0,
) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=backoff,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({**DEFAULT_HEADERS, "User-Agent": user_agent})
    return session


def slugify(value: str, max_len: int = 90) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.lower()).strip("-")
    return slug[:max_len].strip("-") or "document"


def extract_year(text: str, min_year: int = 300, max_year: int = 1958) -> int | None:
    years = [int(y) for y in re.findall(r"\b(3\d{2}|[4-9]\d{2}|1\d{3}|20[0-2]\d)\b", text)]
    valid = [y for y in years if min_year <= y <= max_year]
    return valid[0] if valid else None


def detect_language(text: str, hint: str | list | None = None) -> str:
    if isinstance(hint, list):
        hint = hint[0] if hint else None
    if isinstance(hint, str):
        mapped = LANG_MAP.get(hint.strip().lower())
        if mapped:
            return mapped

    sample = f" {clean_text(text[:8000]).lower()} "
    if len(sample) < 80:
        return "en"
    scores = {
        lang: sum(sample.count(tok) for tok in tokens)
        for lang, tokens in STOPWORDS_BY_LANG.items()
    }
    best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
    return best_lang if best_score >= 3 else "en"


def _split_long_paragraph(para: str, target_len: int = 900) -> list[str]:
    if len(para) <= target_len * 2:
        return [para]
    sentences = re.split(r"(?<=[.!?])\s+", para)
    out: list[str] = []
    buf = ""
    for sent in sentences:
        if len(buf) + len(sent) + 1 <= target_len:
            buf = f"{buf} {sent}".strip()
        else:
            if buf:
                out.append(buf)
            buf = sent
    if buf:
        out.append(buf)
    return out


def text_to_blocks(raw: str, min_len: int = 40) -> list[dict]:
    """Converte texto OCR/PDF/TXT bruto em blocos de parágrafo limpos."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"([^\W\d_])-\n([^\W\d_])", r"\1\2", text, flags=re.UNICODE)

    raw_chunks = [c for c in re.split(r"\n\s*\n+", text) if c.strip()]
    # Fallback se o documento não tiver linhas em branco separando parágrafos
    if len(raw_chunks) < 5 and len(text) > 3000:
        raw_chunks = [c for c in text.splitlines() if c.strip()]

    blocks: list[dict] = []
    for chunk in raw_chunks:
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        lines = [ln for ln in lines if not re.fullmatch(r"[\divxlcdmIVXLCDM\-–—\.]{1,8}", ln)]
        para = clean_text(" ".join(lines))
        if len(para) < min_len:
            continue
        for piece in _split_long_paragraph(para):
            if len(piece) >= min_len:
                blocks.append({"paragraph": len(blocks) + 1, "text": piece})
    return blocks


def extract_text_from_pdf_bytes(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            return ""
    pages: list[str] = []
    for page in reader.pages:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        if txt.strip():
            pages.append(txt)
    return "\n\n".join(pages)


def extract_text_from_epub_bytes(data: bytes) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        html_names = sorted(
            name for name in zf.namelist()
            if name.lower().endswith((".xhtml", ".html", ".htm"))
            and "__macosx" not in name.lower()
        )
        for name in html_names:
            try:
                raw = zf.read(name).decode("utf-8", errors="replace")
            except Exception:
                continue
            soup = BeautifulSoup(raw, "lxml")
            for tag in soup(["script", "style", "nav"]):
                tag.decompose()
            body = soup.body or soup
            txt = body.get_text("\n\n", strip=True)
            if txt:
                parts.append(txt)
    return "\n\n".join(parts)


def extract_html_blocks(html: str, *, min_p_len: int = 35, min_h_len: int = 20) -> tuple[str, list[dict]]:
    soup = BeautifulSoup(html, "lxml")
    title_tag = soup.find("h1") or soup.find("title")
    title = clean_text(title_tag.get_text(" ", strip=True)) if title_tag else "Untitled"

    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()

    root = soup.find("article") or soup.find("main") or soup.body or soup
    blocks: list[dict] = []
    for el in root.find_all(["h2", "h3", "p", "li"]):
        if el.find_parent(["p", "li"]) is not None:
            continue
        txt = clean_text(el.get_text(" ", strip=True))
        min_len = min_h_len if el.name in ("h2", "h3", "li") else min_p_len
        if len(txt) < min_len:
            continue
        low = txt.lower()
        if any(s in low for s in ("copyright ©", "all rights reserved")):
            continue
        blocks.append({"paragraph": len(blocks) + 1, "text": txt})
    return title, blocks


def _is_public_file(file_meta: dict) -> bool:
    priv = str(file_meta.get("private", "")).lower()
    if priv in ("true", "1", "yes"):
        return False
    name = file_meta.get("name", "")
    if "_encrypted" in name.lower() or "_lcp." in name.lower():
        return False
    return True


def _download_archive_file_blocks(session: requests.Session, ident: str, filename: str) -> list[dict]:
    url = f"https://archive.org/download/{ident}/{quote(filename)}"
    resp = session.get(url, timeout=90)
    resp.raise_for_status()

    low = filename.lower()
    if low.endswith(".txt"):
        resp.encoding = resp.apparent_encoding or "utf-8"
        return text_to_blocks(resp.text)
    if low.endswith(".pdf"):
        raw = extract_text_from_pdf_bytes(resp.content)
        return text_to_blocks(raw) if raw else []
    if low.endswith(".epub"):
        raw = extract_text_from_epub_bytes(resp.content)
        return text_to_blocks(raw) if raw else []
    return []


def fetch_archive_item_documents(
    session: requests.Session,
    ident: str,
    *,
    category: str,
    doc_type: str,
    title: str | None = None,
    author: str | None = None,
    year: int | None = None,
    era: str = "pre-1914",
    language: str | None = None,
    multi_volume: bool = False,
    file_prefix_filter: str | None = None,
) -> list[dict]:
    """
    Baixa metadados e conteúdo textual de um item do Archive.org.
    Suporta fallback .txt -> .epub -> .pdf e itens com múltiplos volumes.
    """
    meta_resp = session.get(f"https://archive.org/metadata/{ident}", timeout=30)
    meta_resp.raise_for_status()
    meta_json = meta_resp.json()

    md = meta_json.get("metadata", {})
    if str(md.get("access-restricted-item", "")).lower() == "true":
        return []

    files = [f for f in meta_json.get("files", []) if _is_public_file(f)]
    if file_prefix_filter:
        files = [f for f in files if file_prefix_filter.lower() in f.get("name", "").lower()]

    def by_ext(ext: str) -> list[dict]:
        return [
            f for f in files
            if f.get("name", "").lower().endswith(ext)
            and not f.get("name", "").lower().endswith("_meta.txt")
        ]

    txt_files = sorted(
        by_ext(".txt"),
        key=lambda f: (0 if "_djvu.txt" in f["name"].lower() else 1, -int(f.get("size") or 0)),
    )
    epub_files = sorted(by_ext(".epub"), key=lambda f: int(f.get("size") or 0))
    pdf_files = sorted(
        [f for f in by_ext(".pdf") if not f["name"].lower().endswith("_text.pdf")],
        key=lambda f: int(f.get("size") or 0),
    )

    resolved_author = author or (
        md["creator"][0] if isinstance(md.get("creator"), list) and md["creator"] else md.get("creator")
    ) or "unknown"
    raw_year = year or extract_year(str(md.get("date") or md.get("year") or ""))
    lang_hint = language or md.get("language")
    source_url = f"https://archive.org/details/{ident}"

    if multi_volume:
        # Agrupa por título base do volume (preferindo _djvu.txt, fallback .pdf/.epub)
        volume_groups: dict[str, list[str]] = {}
        for f in txt_files + epub_files + pdf_files:
            fname = f["name"]
            base = re.sub(r"(_djvu\.txt|\.txt|\.epub|\.pdf)$", "", fname, flags=re.IGNORECASE)
            volume_groups.setdefault(base, []).append(fname)

        docs: list[dict] = []
        for idx, (vol_base, candidates) in enumerate(sorted(volume_groups.items()), start=1):
            vol_title = f"{title} — {vol_base}" if title else vol_base
            blocks: list[dict] = []
            for fname in candidates:
                try:
                    blocks = _download_archive_file_blocks(session, ident, fname)
                except Exception:
                    continue
                ok, _ = assess_quality(blocks)
                if ok:
                    break
                blocks = []
            if not blocks:
                continue
            sample = " ".join(b["text"] for b in blocks[:8])
            vol_lang = language or detect_language(sample, lang_hint)
            vol_id = f"{slugify(ident, 50)}-{idx:02d}-{slugify(vol_base, 35)}"
            docs.append(
                build_document(
                    doc_id=vol_id,
                    title=vol_title,
                    author=str(resolved_author),
                    year=raw_year,
                    era=era,
                    category=category,
                    doc_type=doc_type,
                    language=vol_lang,
                    source_url=source_url,
                    blocks=blocks,
                )
            )
        return docs

    # Item único: tenta melhor .txt (desde que passe assess_quality), depois .epub, depois .pdf
    candidates = [f["name"] for f in txt_files] + [f["name"] for f in epub_files] + [f["name"] for f in pdf_files]
    for fname in candidates:
        try:
            blocks = _download_archive_file_blocks(session, ident, fname)
        except Exception:
            continue
        ok, _ = assess_quality(blocks)
        if not ok:
            continue
        sample = " ".join(b["text"] for b in blocks[:8])
        resolved_lang = language or detect_language(sample, lang_hint)
        resolved_title = title or (
            md["title"][0] if isinstance(md.get("title"), list) and md["title"] else md.get("title")
        ) or ident
        return [
            build_document(
                doc_id=slugify(ident, 90),
                title=str(resolved_title),
                author=str(resolved_author),
                year=raw_year,
                era=era,
                category=category,
                doc_type=doc_type,
                language=resolved_lang,
                source_url=source_url,
                blocks=blocks,
            )
        ]
    return []


def save_archive_item(
    session: requests.Session,
    ident: str,
    *,
    out_dir: Path,
    category: str,
    doc_type: str,
    title: str | None = None,
    author: str | None = None,
    year: int | None = None,
    era: str = "pre-1914",
    language: str | None = None,
    multi_volume: bool = False,
    file_prefix_filter: str | None = None,
    force: bool = False,
) -> tuple[int, int, int]:
    """Salva um ou mais documentos de um item do Archive.org; retorna (saved, skipped, rejected)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not multi_volume and not force:
        out_json = out_dir / f"{slugify(ident, 90)}.json"
        if out_json.exists():
            return 0, 1, 0

    docs = fetch_archive_item_documents(
        session,
        ident,
        category=category,
        doc_type=doc_type,
        title=title,
        author=author,
        year=year,
        era=era,
        language=language,
        multi_volume=multi_volume,
        file_prefix_filter=file_prefix_filter,
    )
    if not docs:
        return 0, 0, 1

    saved, skipped, rejected = 0, 0, 0
    for payload in docs:
        out_file = out_dir / f"{payload['id']}.json"
        if out_file.exists() and not force:
            skipped += 1
            continue
        ok, _ = write_document(out_file, payload)
        if ok:
            saved += 1
        else:
            rejected += 1
    return saved, skipped, rejected
