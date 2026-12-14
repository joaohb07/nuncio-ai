import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import re
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

from corpus_schema import assess_quality, build_document, clean_text, write_document
from scraper_utils import (
    BASE_CORPUS,
    ScraperStats,
    build_session,
    detect_language,
    extract_html_blocks,
    extract_text_from_epub_bytes,
    extract_text_from_pdf_bytes,
    extract_year,
    fetch_archive_item_documents,
    slugify,
    text_to_blocks,
)

CATALOG_URLS = [
    "https://www.traditionalcatholic.co/free-catholicbooks/",
    "https://www.traditionalcatholic.co/free-catholic-books-ii/",
]

SKIP_HOSTS = {
    "www.youtube.com",
    "youtube.com",
    "youtu.be",
    "librivox.org",
    "www.librivox.org",
    "www.alleluiaaudiobooks.com",
    "alleluiaaudiobooks.com",
    "play.google.com",
    "books.google.com",
    "www.amazon.com",
    "amazon.com",
    "www.scribd.com",
    "scribd.com",
    "isidore.co",
    "www.isidore.co",
}

SKIP_EXTENSIONS = (".mp3", ".m4a", ".m4b", ".ogg", ".wav", ".mp4", ".avi", ".mobi", ".azw3", ".zip")
VOLUME_RE = re.compile(r"^(vol\.?|volume|book|part|pt\.?|tome|tomo)\s*[ivxlcdm\d]+", re.IGNORECASE)
ARCHIVE_ID_RE = re.compile(r"archive\.org/(?:details|download)/([^/?#]+)", re.IGNORECASE)
MAX_DOWNLOAD_BYTES = 60 * 1024 * 1024  # 60 MB

CATEGORY_TYPES = {
    "01_concilios": "Ecumenical Council",
    "02_magisterio_papal": "Papal Document",
    "03_patristica": "Patristic Work",
    "04_catecismos": "Catechism",
    "05_livros_pre_1914": "Traditional Catholic Book",
    "06_historia_da_igreja": "Church History",
}


@dataclass
class BookEntry:
    title: str
    author: str
    category: str
    section: str
    mirrors: list[str]
    year: int | None = None


class DomainRateLimiter:
    """Garante intervalo mínimo entre requisições para o mesmo domínio."""

    def __init__(self, min_interval: float = 0.45):
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_hit: dict[str, float] = {}

    def wait(self, url: str) -> None:
        host = urlparse(url).netloc.lower()
        with self._lock:
            now = time.monotonic()
            last = self._last_hit.get(host, 0.0)
            delay = self.min_interval - (now - last)
            if delay > 0:
                time.sleep(delay)
            self._last_hit[host] = time.monotonic()


def classify_category(section: str, title: str, urls: list[str]) -> str:
    sec = section.lower()
    tit = title.lower()
    joined_urls = " ".join(urls).lower()
    if "catechism" in sec or "catechism" in tit:
        return "04_catecismos"
    if "church fathers" in sec or "patristic" in sec:
        return "03_patristica"
    if "papalencyclicals.net/councils" in joined_urls:
        return "01_concilios"
    if "papalencyclicals.net" in joined_urls or "encyclical" in sec:
        return "02_magisterio_papal"
    if "history" in sec or "history of the church" in tit or "history of church" in tit:
        return "06_historia_da_igreja"
    return "05_livros_pre_1914"


def parse_title_and_author(raw_text: str, fallback_title: str) -> tuple[str, str]:
    # Remove sufixos como "– pdf, text, epub, kindle format; or audiobook here"
    cleaned = clean_text(raw_text)
    head = re.split(r"\s+[–—-]\s+(?:pdf|text|epub|kindle|read|audio|html|mobi)\b", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    head = re.sub(r":\s*vol\.?\s*[ivxlcdm\d]+.*$", "", head, flags=re.IGNORECASE).strip(" :-–—")
    if not head or len(head) < 3:
        head = clean_text(fallback_title) or "Untitled"

    author = "unknown"
    m = re.search(r"\(([^()]{3,80})\)\s*$", head)
    if m:
        candidate = clean_text(m.group(1))
        if not re.search(r"\b(vol\.?|ed\.?|trans\.?|1\d{3})\b", candidate, re.IGNORECASE) or len(candidate) > 6:
            author = candidate
            head = clean_text(head[:m.start()]) or head
    return head, author


def is_usable_url(url: str, link_text: str, context_before: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.netloc.lower()
    if host in SKIP_HOSTS:
        return False
    low_url = url.lower()
    low_txt = link_text.lower()
    if any(low_url.split("?")[0].endswith(ext) for ext in SKIP_EXTENSIONS):
        return False
    if "librivox" in low_url or "audiobook" in low_txt:
        return False
    if re.search(r"\baudiobook\s*$", context_before.lower()):
        return False
    # Links internos de traditionalcatholic.co só interessam se forem uploads diretos (.pdf, .txt, etc.)
    if "traditionalcatholic.co" in host and "/wp-content/uploads/" not in low_url:
        return False
    return True


def mirror_priority(url: str) -> tuple[int, str]:
    low = url.lower()
    if "archive.org/" in low:
        return (0, url)
    if low.split("?")[0].endswith(".txt"):
        return (1, url)
    if low.split("?")[0].endswith((".html", ".htm")):
        return (2, url)
    if low.split("?")[0].endswith(".pdf"):
        return (3, url)
    if low.split("?")[0].endswith(".epub"):
        return (4, url)
    return (5, url)


def extract_catalog_entries(session: requests.Session) -> list[BookEntry]:
    entries: list[BookEntry] = []
    seen_mirror_keys: set[str] = set()

    for page_url in CATALOG_URLS:
        resp = session.get(page_url, timeout=30)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or "utf-8"

        # Corta antes da seção de comentários (#comments)
        html_main = re.split(r'<div[^>]+id=["\']comments["\']', resp.text, maxsplit=1, flags=re.IGNORECASE)[0]
        soup = BeautifulSoup(html_main, "lxml")
        root = soup.find("div", class_=re.compile(r"\bentry-content\b")) or soup.body or soup

        current_section = "Traditional Catholic Books"

        for p in root.find_all(["h2", "h3", "p"]):
            links = p.find_all("a", href=True)
            p_text = clean_text(p.get_text(" ", strip=True))
            if not p_text:
                continue

            # Detecta cabeçalhos de seção (sem links de livros)
            if p.name in ("h2", "h3") or (not links and len(p_text) < 90 and (p.find("strong") or p.find("span"))):
                current_section = p_text
                continue

            if not links:
                continue

            usable: list[tuple[str, str]] = []
            for a in links:
                full = urljoin(page_url, a["href"]).split("#")[0]
                link_txt = clean_text(a.get_text(" ", strip=True))
                prev_text = str(a.previous_sibling or "")[-30:]
                if is_usable_url(full, link_txt, prev_text):
                    usable.append((full, link_txt))

            if not usable:
                continue

            base_title, author = parse_title_and_author(p_text, usable[0][1])
            year = extract_year(p_text, min_year=1200, max_year=1965)

            # Verifica se os links são volumes distintos (vol. I, vol. II, etc.)
            volume_links = [(u, t) for u, t in usable if VOLUME_RE.match(t)]
            if len(volume_links) >= 2:
                for vol_url, vol_label in volume_links:
                    key = vol_url.lower().rstrip("/")
                    if key in seen_mirror_keys:
                        continue
                    seen_mirror_keys.add(key)
                    vol_title = f"{base_title} ({vol_label})"
                    cat = classify_category(current_section, vol_title, [vol_url])
                    entries.append(
                        BookEntry(
                            title=vol_title,
                            author=author,
                            category=cat,
                            section=current_section,
                            mirrors=[vol_url],
                            year=year,
                        )
                    )
                continue

            # Caso normal: todos os links da linha são mirrors alternativos da mesma obra
            ordered_mirrors = [u for _, u in sorted(((mirror_priority(u), u) for u, _ in usable), key=lambda x: x[0])]
            # Deduplica se todos os mirrors principais já foram vistos
            canonical_keys = []
            for m_url in ordered_mirrors:
                if arch := ARCHIVE_ID_RE.search(m_url):
                    canonical_keys.append(f"ia:{arch.group(1).lower()}")
                else:
                    canonical_keys.append(m_url.lower().rstrip("/"))
            if all(k in seen_mirror_keys for k in canonical_keys):
                continue
            seen_mirror_keys.update(canonical_keys)

            cat = classify_category(current_section, base_title, ordered_mirrors)
            entries.append(
                BookEntry(
                    title=base_title,
                    author=author,
                    category=cat,
                    section=current_section,
                    mirrors=ordered_mirrors,
                    year=year,
                )
            )

    return entries


def _download_bytes_limited(session: requests.Session, url: str) -> tuple[bytes, str]:
    with session.get(url, timeout=(10, 45), stream=True) as resp:
        resp.raise_for_status()
        content_len = resp.headers.get("Content-Length")
        if content_len and content_len.isdigit() and int(content_len) > MAX_DOWNLOAD_BYTES:
            raise ValueError(f"Arquivo muito grande ({int(content_len)} bytes)")
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError("Limite de tamanho excedido durante download")
            chunks.append(chunk)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        return b"".join(chunks), ctype


def process_entry(
    entry: BookEntry,
    get_session,
    limiter: DomainRateLimiter,
    seen_doc_ids: set[str],
    id_lock: threading.Lock,
    force: bool = False,
) -> str:
    """Tenta baixar a obra usando seus mirrors em ordem de prioridade. Retorna status."""
    session = get_session()
    out_dir = BASE_CORPUS / entry.category
    out_dir.mkdir(parents=True, exist_ok=True)
    doc_type = CATEGORY_TYPES[entry.category]

    for mirror_url in entry.mirrors:
        # 1) Archive.org item
        if arch := ARCHIVE_ID_RE.search(mirror_url):
            ident = arch.group(1)
            doc_id = slugify(ident, 90)
            out_file = out_dir / f"{doc_id}.json"

            with id_lock:
                if doc_id in seen_doc_ids and not force:
                    return "skipped"
                if out_file.exists() and not force:
                    seen_doc_ids.add(doc_id)
                    return "skipped"

            limiter.wait(mirror_url)
            try:
                docs = fetch_archive_item_documents(
                    session,
                    ident,
                    category=entry.category,
                    doc_type=doc_type,
                    title=entry.title,
                    author=entry.author if entry.author != "unknown" else None,
                    year=entry.year,
                    era="pre-1914" if (entry.year and entry.year <= 1914) else "pre-vatican-ii",
                )
            except Exception:
                docs = []

            if docs:
                payload = docs[0]
                ok, _ = write_document(out_file, payload)
                if ok:
                    with id_lock:
                        seen_doc_ids.add(doc_id)
                    return "saved"
            continue

        # 2) Direct URL (.txt, .pdf, .epub, .html)
        doc_id = f"tc-{slugify(entry.title, 70)}-{slugify(urlparse(mirror_url).path, 15)}"
        out_file = out_dir / f"{doc_id}.json"
        with id_lock:
            if doc_id in seen_doc_ids and not force:
                return "skipped"
            if out_file.exists() and not force:
                seen_doc_ids.add(doc_id)
                return "skipped"

        limiter.wait(mirror_url)
        try:
            raw_bytes, ctype = _download_bytes_limited(session, mirror_url)
        except Exception:
            continue

        low_path = urlparse(mirror_url).path.lower()
        blocks: list[dict] = []
        if "application/pdf" in ctype or low_path.endswith(".pdf"):
            if not raw_bytes.lstrip().startswith(b"%PDF"):
                continue
            try:
                raw_txt = extract_text_from_pdf_bytes(raw_bytes)
                blocks = text_to_blocks(raw_txt)
            except Exception:
                blocks = []
        elif "epub" in ctype or low_path.endswith(".epub"):
            try:
                raw_txt = extract_text_from_epub_bytes(raw_bytes)
                blocks = text_to_blocks(raw_txt)
            except Exception:
                blocks = []
        elif "text/plain" in ctype or low_path.endswith(".txt"):
            blocks = text_to_blocks(raw_bytes.decode("utf-8", errors="replace"))
        elif "text/html" in ctype or "xhtml" in ctype or low_path.endswith((".html", ".htm", "/")):
            html_str = raw_bytes.decode("utf-8", errors="replace")
            _, blocks = extract_html_blocks(html_str)
        else:
            continue

        ok, _ = assess_quality(blocks)
        if not ok:
            continue

        sample = " ".join(b["text"] for b in blocks[:8])
        lang = detect_language(sample)
        year = entry.year or extract_year(sample, min_year=1200, max_year=1965)
        payload = build_document(
            doc_id=doc_id,
            title=entry.title,
            author=entry.author,
            year=year,
            era="pre-1914" if (year and year <= 1914) else "pre-vatican-ii",
            category=entry.category,
            doc_type=doc_type,
            language=lang,
            source_url=mirror_url,
            blocks=blocks,
        )
        ok, _ = write_document(out_file, payload)
        if ok:
            with id_lock:
                seen_doc_ids.add(doc_id)
            return "saved"

    return "rejected"


def run(limit: int | None = None, force: bool = False, workers: int = 4) -> ScraperStats:
    stats = ScraperStats("traditionalcatholic")
    session = build_session()
    limiter = DomainRateLimiter(min_interval=0.4)

    print("=== Crawling TraditionalCatholic.co Book Catalogs (Part I & II) ===")
    entries = extract_catalog_entries(session)
    print(f"Discovered {len(entries)} unique book entries across both catalogs")

    if limit is not None:
        entries = entries[:limit]
        print(f"Applying limit: processing first {limit} entries")

    # Pre-popula IDs já existentes no corpus para evitar duplicação com outros scrapers
    seen_doc_ids: set[str] = set()
    if BASE_CORPUS.exists():
        for json_file in BASE_CORPUS.rglob("*.json"):
            seen_doc_ids.add(json_file.stem)
    id_lock = threading.Lock()
    thread_local = threading.local()

    def get_thread_session() -> requests.Session:
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = build_session()
            thread_local.session = sess
        return sess

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [
            pool.submit(process_entry, entry, get_thread_session, limiter, seen_doc_ids, id_lock, force)
            for entry in entries
        ]
        for fut in tqdm(as_completed(futures), total=len(futures), desc="TraditionalCatholic", unit="book"):
            try:
                status = fut.result()
                if status == "saved":
                    stats.saved += 1
                elif status == "skipped":
                    stats.skipped += 1
                else:
                    stats.rejected += 1
            except Exception:
                stats.errors += 1

    print(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape free traditional Catholic books from traditionalcatholic.co")
    parser.add_argument("--limit", type=int, default=None, help="Optional max books (default: all)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing JSON files")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent download workers (default: 4)")
    args = parser.parse_args()
    run(limit=args.limit, force=args.force, workers=args.workers)
