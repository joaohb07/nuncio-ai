import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from corpus_schema import build_document, clean_text, write_document

BASE_CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"
ROOT_URL = "https://www.newadvent.org/fathers/"
HEADERS = {"User-Agent": "NuncioAI-CorpusBuilder/2.2 (Patristic Research Archive)"}

# Páginas de índice têm 4 dígitos (ex: 0101.htm). Capítulos/obras completas têm 5 ou 6 dígitos (ex: 01011.htm, 110101.htm).
INDEX_RE = re.compile(r"^/fathers/(\d{4})\.htm$", re.IGNORECASE)
CONTENT_RE = re.compile(r"^/fathers/(\d{5,6})\.htm$", re.IGNORECASE)

BOILERPLATE_PHRASES = (
    "about this page",
    "source. translated by",
    "contact information",
    "copyright ©",
    "new advent",
    "encyclopedia",
    "bible",
    "summa",
    "fathers",
    "church fathers",
    "back to",
    "next chapter",
    "previous chapter",
)


def build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(HEADERS)
    return session


def slugify(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return value[:80] or "work"


def parse_author_from_heading(soup: BeautifulSoup) -> str:
    """Extrai o nome do Padre da Igreja a partir do h1/title do New Advent."""
    h1 = soup.find("h1")
    raw = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw and soup.title:
        raw = clean_text(soup.title.get_text(" ", strip=True))
    # Ex: "CHURCH FATHERS: First Epistle to the Corinthians (Clement of Rome)"
    raw = re.sub(r"^CHURCH FATHERS:\s*", "", raw, flags=re.IGNORECASE)
    m = re.search(r"\(([^()]+)\)\s*$", raw)
    if m:
        candidate = clean_text(m.group(1))
        if len(candidate) >= 3 and not candidate.lower().startswith("book "):
            return candidate
    return raw or "Church Fathers"


def parse_title(soup: BeautifulSoup, fallback: str) -> str:
    h1 = soup.find("h1")
    raw = clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw and soup.title:
        raw = clean_text(soup.title.get_text(" ", strip=True))
    raw = re.sub(r"^CHURCH FATHERS:\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"^NEW ADVENT:\s*", "", raw, flags=re.IGNORECASE)
    return raw or fallback


def discover_patristic_links(session: requests.Session) -> list[tuple[str, str]]:
    """
    Percorre /fathers/ e os sub-índices de 4 dígitos para mapear
    todos os arquivos de texto (5-6 dígitos) junto com o nome do autor/seção.
    Retorna lista ordenada de (code, url).
    """
    resp = session.get(ROOT_URL, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    index_pages: list[str] = []
    seen_indexes: set[str] = set()
    content_map: dict[str, str] = {}

    for a in soup.find_all("a", href=True):
        full = urljoin(ROOT_URL, a["href"]).split("#")[0].split("?")[0]
        parsed = urlparse(full)
        if parsed.netloc not in ("www.newadvent.org", "newadvent.org"):
            continue
        if INDEX_RE.match(parsed.path):
            if full not in seen_indexes:
                seen_indexes.add(full)
                index_pages.append(full)
        elif m := CONTENT_RE.match(parsed.path):
            content_map[m.group(1)] = full

    print(f"Found {len(index_pages)} author/work index pages and {len(content_map)} direct works on root")

    for idx_url in index_pages:
        try:
            r = session.get(idx_url, timeout=25)
            r.raise_for_status()
            sub_soup = BeautifulSoup(r.text, "lxml")
            for a in sub_soup.find_all("a", href=True):
                full = urljoin(idx_url, a["href"]).split("#")[0].split("?")[0]
                parsed = urlparse(full)
                if parsed.netloc not in ("www.newadvent.org", "newadvent.org"):
                    continue
                if m := CONTENT_RE.match(parsed.path):
                    content_map.setdefault(m.group(1), full)
            time.sleep(0.35)
        except Exception as e:
            print(f"   [WARN] Index {idx_url}: {e}")

    return sorted(content_map.items(), key=lambda kv: kv[0])


def extract_patristic_blocks(html: str, code: str) -> tuple[str, str, list[dict]]:
    soup = BeautifulSoup(html, "lxml")
    title = parse_title(soup, f"Fathers {code}")
    author = parse_author_from_heading(soup)

    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "table"]):
        # No New Advent, tabelas costumam ser barras de navegação ou índices laterais;
        # o corpo patrístico fica em <p>, <h2>, <h3> fora de tabelas.
        tag.decompose()

    root = soup.find("div", id="springfield2") or soup.body or soup
    blocks: list[dict] = []

    for el in root.find_all(["h2", "h3", "p"]):
        if el.find_parent("p") is not None:
            continue
        txt = clean_text(el.get_text(" ", strip=True))
        min_len = 20 if el.name in ("h2", "h3") else 45
        if len(txt) < min_len:
            continue
        low = txt.lower()
        if any(phrase in low for phrase in BOILERPLATE_PHRASES):
            continue
        # Ignora linhas que são apenas breadcrumbs tipo "Home > Fathers > ..."
        if txt.count(">") >= 2 and len(txt) < 120:
            continue
        blocks.append({"paragraph": len(blocks) + 1, "text": txt})

    return title, author, blocks


def run(limit: int | None = None, force: bool = False) -> None:
    out_dir = BASE_CORPUS / "03_patristica"
    out_dir.mkdir(parents=True, exist_ok=True)

    session = build_session()
    print("=== Crawling New Advent Church Fathers ===")
    works = discover_patristic_links(session)
    print(f"Total unique patristic chapters/works discovered: {len(works)}")

    if limit:
        works = works[:limit]
        print(f"Applying limit: processing first {limit} items")

    saved, skipped, rejected = 0, 0, 0

    for code, url in works:
        existing = list(out_dir.glob(f"{code}_*.json"))
        if existing and not force:
            skipped += 1
            continue

        try:
            resp = session.get(url, timeout=25)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding or "utf-8"

            title, author, blocks = extract_patristic_blocks(resp.text, code)
            doc_id = f"{code}_{slugify(title)}"
            out_file = out_dir / f"{doc_id}.json"

            payload = build_document(
                doc_id=doc_id,
                title=title,
                author=author,
                year=None,
                era="patristic",
                category="03_patristica",
                doc_type="Patristic Work",
                language="en",
                source_url=url,
                blocks=blocks,
            )
            ok, reason = write_document(out_file, payload)
            if ok:
                saved += 1
                print(f"   [SAVED] {out_file.name} | {author} ({payload['total_paragraphs']} blocks)")
            else:
                rejected += 1
                print(f"   [REJECTED] {code} ({title}): {reason}")

            time.sleep(0.5)
        except Exception as e:
            print(f"   [ERROR] {url}: {e}")

    print(f"\n=== Done: saved={saved}, skipped={skipped}, rejected={rejected} ===")


if __name__ == "__main__":
    # First we test with 30, then we can run the full crawl
    run(limit=30)