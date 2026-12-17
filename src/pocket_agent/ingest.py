"""Read the files in a folder, cut them into chunks, embed and store them.

The steps:
  1. iter_files()  - find the files we can read (skip hidden, binary, huge files)
  2. read_file()   - get the text out of each file (see readers.py)
  3. chunk_document() - cut text into pieces, following headings and
                     paragraphs so each piece is about one topic
  4. ingest()      - embed the pieces with Ollama and save them in ChromaDB,
                     but only for files that are new or have changed
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import llm, readers
from .config import AgentConfig
from .readers import (  # noqa: F401  (re-exported: older code imports these from here)
    CONTAINER_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    TEXT_EXTENSIONS,
    html_to_markdown,
    read_file,
    table_to_text,
)
from .safety import is_inside

# Rough rule of thumb: 1 token is about 0.75 English words.
WORDS_PER_TOKEN = 0.75

# A function that turns a list of texts into a list of vectors.
EmbedFn = Callable[[list[str]], list[list[float]]]

# Bump this when the way files are chunked or embedded changes:
# existing agents then rebuild their index automatically on the next update.
INDEX_VERSION = 2

# ---------------------------------------------------------------------------
# 1. Finding files
# ---------------------------------------------------------------------------


def iter_files(folder: Path, max_bytes: int) -> Iterator[Path]:
    """Yield every readable file in `folder` (and its subfolders).

    Skipped: hidden files/folders (names starting with '.'), unsupported
    types, files bigger than `max_bytes`, text files that look binary,
    and symlinks pointing outside the folder.
    """
    folder = Path(folder).resolve()
    for current, dirnames, filenames in os.walk(folder):
        # Editing `dirnames` in place tells os.walk not to go into hidden folders.
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for filename in sorted(filenames):
            path = Path(current) / filename
            if skip_reason(folder, path, max_bytes) is None:
                yield path


def skip_reason(folder: Path, path: Path, max_bytes: int) -> str | None:
    """Why we would skip this file, or None if it's fine to read."""
    if path.name.startswith("."):
        return "hidden"
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return "unsupported type"
    if not is_inside(folder, path):
        return "outside the folder (symlink)"
    if not path.is_file():
        return "not a file"
    if path.stat().st_size > max_bytes:
        return "too big"
    if path.suffix.lower() not in CONTAINER_EXTENSIONS and looks_binary(path):
        return "binary"
    return None


def looks_binary(path: Path) -> bool:
    """A text file should not contain NUL bytes in its first few KB."""
    with open(path, "rb") as f:
        return b"\x00" in f.read(4096)


# ---------------------------------------------------------------------------
# 3. Chunking
# ---------------------------------------------------------------------------


def chunk_text(text: str, chunk_tokens: int = 800, overlap_tokens: int = 80) -> list[str]:
    """Cut text into pieces of about `chunk_tokens` tokens.

    Neighbouring pieces share `overlap_tokens` tokens, so a sentence that
    falls on a border still appears whole in at least one piece.
    We count words (not real tokens) to keep it simple.
    """
    words = text.split()
    if not words:
        return []
    size = max(1, int(chunk_tokens * WORDS_PER_TOKEN))
    overlap = int(overlap_tokens * WORDS_PER_TOKEN)
    step = max(1, size - overlap)
    chunks = []
    for start in range(0, len(words), step):
        chunks.append(" ".join(words[start : start + size]))
        if start + size >= len(words):
            break
    return chunks


@dataclass
class Piece:
    """One chunk of a file, ready to be embedded."""

    text: str
    page: int | None  # PDF page number, None for other files
    section: str  # heading path like "Manual › Descaling", or "" if none


# Files whose "# headings" we follow when chunking (docx and html headings
# are turned into markdown headings when reading them).
MARKDOWN_TYPES = {
    ".md", ".markdown", ".docx", ".html", ".htm", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub",
}  # fmt: skip
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def split_sections(text: str) -> list[tuple[str, str]]:
    """Split markdown text at its headings: [(heading_path, body), ...]

    "## Descaling" inside "# BrewMate Manual" gets the path
    "BrewMate Manual › Descaling". Lines inside ``` code blocks are never
    treated as headings.
    """
    sections: list[tuple[str, str]] = []
    path: list[str] = []
    body: list[str] = []
    in_code = False

    def flush():
        content = "\n".join(body).strip()
        if content:
            sections.append((" › ".join(path), content))

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        match = None if in_code else _HEADING.match(line)
        if match:
            flush()
            body = []
            level = len(match.group(1))
            path = path[: level - 1] + [match.group(2).strip()]
        else:
            body.append(line)
    flush()
    return sections


def pack_paragraphs(text: str, chunk_tokens: int, overlap_tokens: int) -> list[str]:
    """Group whole paragraphs into chunks of about `chunk_tokens` tokens.

    Paragraphs are kept together (so a table or a list stays in one piece).
    Only a paragraph that is bigger than a whole chunk gets cut by words.
    If the last paragraph of a chunk is short, it is repeated at the start
    of the next chunk, as overlap.
    """
    size = max(1, int(chunk_tokens * WORDS_PER_TOKEN))
    overlap = int(overlap_tokens * WORDS_PER_TOKEN)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    chunks: list[str] = []
    current: list[str] = []
    current_words = 0
    for paragraph in paragraphs:
        words = len(paragraph.split())
        if words > size:  # a huge paragraph: cut it by words
            if current:
                chunks.append("\n\n".join(current))
            chunks.extend(chunk_text(paragraph, chunk_tokens, overlap_tokens))
            current, current_words = [], 0
        elif current_words + words > size:  # chunk is full: start a new one
            chunks.append("\n\n".join(current))
            last = current[-1]
            last_words = len(last.split())
            if last_words <= overlap and last_words + words <= size:
                current, current_words = [last, paragraph], last_words + words
            else:
                current, current_words = [paragraph], words
        else:
            current.append(paragraph)
            current_words += words
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def chunk_document(
    pages: list[tuple[int | None, str]], markdown: bool, chunk_tokens: int, overlap_tokens: int
) -> list[Piece]:
    """Cut a whole file (as returned by read_file) into Pieces."""
    pieces = []
    for page, text in pages:
        sections = split_sections(text) if markdown else [("", text)]
        for section, body in sections:
            for chunk in pack_paragraphs(body, chunk_tokens, overlap_tokens):
                pieces.append(Piece(text=chunk, page=page, section=section))
    return pieces


# ---------------------------------------------------------------------------
# 4. The vector store (ChromaDB) and the index of ingested files
# ---------------------------------------------------------------------------


def open_collection(config: AgentConfig):
    """Open (or create) this agent's ChromaDB collection."""
    import chromadb
    from chromadb.config import Settings

    client = chromadb.PersistentClient(
        path=str(config.home / "db"),
        settings=Settings(anonymized_telemetry=False),  # stay fully offline
    )
    # embedding_function=None: we always give Chroma our own Ollama vectors.
    return client.get_or_create_collection(
        name="chunks",
        metadata={"hnsw:space": "cosine"},
        embedding_function=None,
    )


def reset_collection(config: AgentConfig):
    """Throw away all stored chunks and return a fresh, empty collection."""
    collection = open_collection(config)
    ids = collection.get(include=[])["ids"]
    for start in range(0, len(ids), 1000):
        collection.delete(ids=ids[start : start + 1000])
    return collection


def index_settings(config: AgentConfig) -> str:
    """Everything that changes how chunks look. If it changes, re-embed all."""
    settings = f"v{INDEX_VERSION}|{config.embed_model}|{config.chunk_size}|{config.chunk_overlap}"
    if config.provider != "ollama":
        # Another server may compute different vectors for the same model name.
        settings += f"|{config.provider}"
    return settings


def load_index(config: AgentConfig) -> dict:
    """index.json: {"settings": "...", "files": {path: {mtime, size, sha256}}}"""
    path = config.home / "index.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if "files" in data:
            return data
    return {"settings": "", "files": {}}  # nothing yet (or an old format)


def waits_for_ocr(entry: dict, rel: str) -> bool:
    """A PDF that gave no text before OCR was installed: read it again now."""
    return (
        rel.lower().endswith(".pdf")
        and entry.get("no_text", False)
        and not entry.get("ocr", False)
        and readers.ocr_available()
    )


def indexed_files(config: AgentConfig) -> dict:
    return load_index(config)["files"]


@dataclass
class Changes:
    """What changed in the folder since the last ingest (a quick check)."""

    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    settings_changed: bool = False

    @property
    def count(self) -> int:
        return len(self.new) + len(self.changed) + len(self.deleted)

    def __bool__(self) -> bool:
        return self.count > 0 or self.settings_changed


def scan_changes(config: AgentConfig) -> Changes:
    """Compare the folder with index.json using size and time only (fast)."""
    index = load_index(config)
    old = index["files"]
    changes = Changes(settings_changed=index["settings"] != index_settings(config))
    folder = config.folder_path.resolve()
    if not folder.is_dir():
        return changes
    seen = set()
    for path in iter_files(folder, int(config.max_file_mb * 1024 * 1024)):
        rel = path.relative_to(folder).as_posix()
        seen.add(rel)
        stat = path.stat()
        if rel not in old:
            changes.new.append(rel)
        elif (
            old[rel]["mtime"] != stat.st_mtime
            or old[rel]["size"] != stat.st_size
            or waits_for_ocr(old[rel], rel)
        ):
            changes.changed.append(rel)
    changes.deleted = [rel for rel in old if rel not in seen]
    return changes


def save_index(config: AgentConfig, index: dict) -> None:
    config.home.mkdir(parents=True, exist_ok=True)
    (config.home / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Putting it together
# ---------------------------------------------------------------------------


@dataclass
class IngestResult:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0
    failed: dict[str, str] = field(default_factory=dict)  # path -> error message
    empty: list[str] = field(default_factory=list)  # files with no readable text
    rebuilt: bool = False  # True if settings changed and everything was re-embedded

    def summary(self) -> str:
        text = "Rebuilt the search index (settings changed). " if self.rebuilt else ""
        text += (
            f"{len(self.added)} added, {len(self.updated)} updated, "
            f"{len(self.removed)} removed, {self.unchanged} unchanged"
        )
        if self.failed:
            text += f", {len(self.failed)} failed"
        if self.empty:
            text += f", {len(self.empty)} without text"
        return text


def ingest(
    config: AgentConfig,
    embed_fn: EmbedFn | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> IngestResult:
    """Bring the agent's database up to date with its folder.

    Only new or changed files are embedded again; chunks of deleted files
    are removed. `on_progress(file, done, total)` is called after each file
    (the CLI uses it for the progress bar).
    """
    if embed_fn is None:
        llm.use_config(config)  # Ollama or an OpenAI-style server

        def embed_fn(texts):
            return llm.embed(texts, config.embed_model, kind="document")

    folder = config.folder_path.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"Folder not found: {folder}")

    result = IngestResult()
    index = load_index(config)
    if index["settings"] != index_settings(config):
        # First run, or the embedding model / chunk size changed:
        # old vectors can't be mixed with new ones, so start again.
        result.rebuilt = bool(index["files"])
        collection = reset_collection(config)
        old_index: dict = {}
    else:
        collection = open_collection(config)
        old_index = index["files"]
    new_index: dict = {}

    files = list(iter_files(folder, int(config.max_file_mb * 1024 * 1024)))
    for done, path in enumerate(files, start=1):
        rel = path.relative_to(folder).as_posix()  # e.g. "notes/week1.md"
        stat = path.stat()
        old = old_index.get(rel)
        retry = old is not None and waits_for_ocr(old, rel)  # OCR was installed since

        # Quick check first: same size and modification time -> unchanged.
        if old and not retry and old["mtime"] == stat.st_mtime and old["size"] == stat.st_size:
            new_index[rel] = old
            result.unchanged += 1
        else:
            digest = file_hash(path)
            if old and not retry and old["sha256"] == digest:
                # Touched but the content is the same: no need to re-embed.
                result.unchanged += 1
                chunks = None
            else:
                try:
                    chunks = _embed_file(collection, path, rel, config, embed_fn)
                except Exception as error:  # a broken PDF should not stop everything
                    result.failed[rel] = str(error)
                    if old:
                        new_index[rel] = old  # keep the old chunks for now
                    if on_progress:
                        on_progress(rel, done, len(files))
                    continue
                (result.updated if old else result.added).append(rel)
            entry = {"mtime": stat.st_mtime, "size": stat.st_size, "sha256": digest}
            if chunks is None:  # not re-read: keep what we knew about it
                entry.update({k: old[k] for k in ("no_text", "ocr") if k in old})
            elif chunks == 0:
                result.empty.append(rel)
                # Remember it, so it's read again once OCR is installed.
                entry.update(no_text=True, ocr=readers.ocr_available())
            new_index[rel] = entry

        if on_progress:
            on_progress(rel, done, len(files))

    # Files that were ingested before but are gone now.
    for rel in old_index:
        if rel not in new_index:
            collection.delete(where={"source": rel})
            result.removed.append(rel)

    save_index(config, {"settings": index_settings(config), "files": new_index})
    return result


def _embed_file(collection, path: Path, rel: str, config: AgentConfig, embed_fn: EmbedFn) -> int:
    """Replace all chunks of one file in the database. Returns the number of chunks."""
    markdown = path.suffix.lower() in MARKDOWN_TYPES
    pieces = chunk_document(read_file(path), markdown, config.chunk_size, config.chunk_overlap)
    ids, texts, to_embed, metadatas = [], [], [], []
    for i, piece in enumerate(pieces):
        ids.append(f"{rel}::{i}")
        texts.append(piece.text)
        # The file name and section help the search: a question about
        # "descaling the coffee machine" finds the right part of the right file.
        title = f"{rel} › {piece.section}" if piece.section else rel
        to_embed.append(f"{title}\n\n{piece.text}")
        # ChromaDB metadata can't be None, so 0 means "no page number".
        metadatas.append({"source": rel, "page": piece.page or 0, "section": piece.section})

    collection.delete(where={"source": rel})  # remove the old version first
    if not texts:
        return 0
    batch = 32  # embed a few chunks at a time
    for start in range(0, len(texts), batch):
        end = start + batch
        collection.add(
            ids=ids[start:end],
            documents=texts[start:end],
            metadatas=metadatas[start:end],
            embeddings=embed_fn(to_embed[start:end]),
        )
    return len(texts)
