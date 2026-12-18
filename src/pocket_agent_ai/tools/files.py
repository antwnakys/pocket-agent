"""The built-in tools.

search_files, read_file   need 'read'
write_note                needs 'write'   (creates new files only)
append_to_file            needs 'modify'  (changes a file; the user must say yes each time)
"""

from __future__ import annotations

from ..ingest import SUPPORTED_EXTENSIONS, iter_files
from ..ingest import read_file as extract_text
from ..safety import PermissionDenied, resolve_in_sandbox
from .base import Tool, ToolContext

MAX_READ_CHARS = 6000  # don't flood a small model's memory with a huge file
MAX_SEARCH_RESULTS = 20
MAX_APPEND_CHARS = 20_000  # one append can't dump a huge amount of text
# Only plain-text files can be appended to (appending to a PDF would break it).
APPENDABLE = {".md", ".markdown", ".txt", ".text", ".org", ".rst", ".log"}


def search_files(ctx: ToolContext, query: str) -> str:
    """Find lines that contain all the words of `query` (case-insensitive)."""
    ctx.guard.check("search_files", ".", "read")
    words = query.lower().split()
    if not words:
        return "Please give some words to search for."

    folder = ctx.guard.folder
    max_bytes = int(ctx.config.max_file_mb * 1024 * 1024)
    matches = []
    for path in iter_files(folder, max_bytes):
        rel = path.relative_to(folder).as_posix()
        try:
            pages = extract_text(path)
        except Exception:
            continue  # skip files we can't read
        for page, text in pages:
            for line in text.splitlines():
                if all(word in line.lower() for word in words):
                    where = f"{rel} (page {page})" if page else rel
                    matches.append(f"{where}: {line.strip()[:200]}")
                    if len(matches) >= MAX_SEARCH_RESULTS:
                        return "\n".join(matches) + "\n(more results not shown)"
    return "\n".join(matches) if matches else f"No lines found containing: {query}"


def read_file(ctx: ToolContext, path: str) -> str:
    """Return the text of one file inside the folder."""
    safe_path = ctx.guard.check("read_file", path, "read")
    if not safe_path.is_file():
        return f"File not found: {path}"
    if safe_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return f"Can't read this type of file: {safe_path.suffix}"
    parts = []
    for page, text in extract_text(safe_path):
        parts.append(f"[page {page}]\n{text}" if page else text)
    text = "\n\n".join(parts)
    if len(text) > MAX_READ_CHARS:
        text = text[:MAX_READ_CHARS] + "\n... (file truncated)"
    return text


def write_note(ctx: ToolContext, filename: str, content: str) -> str:
    """Save a NEW markdown file inside the folder. Never overwrites."""
    if not filename.lower().endswith(".md"):
        filename += ".md"
    safe_path = ctx.guard.check("write_note", filename, "write")
    if safe_path.exists():
        # 'write' may only create files; changing existing ones needs 'modify'.
        return f"A file called {filename} already exists. Choose a different name."
    safe_path.parent.mkdir(parents=True, exist_ok=True)
    safe_path.write_text(content, encoding="utf-8")
    return f"Saved the note as {filename}"


def append_to_file(ctx: ToolContext, path: str, text: str) -> str:
    """Add text to the end of an existing text file (after the user agrees)."""
    if not text.strip():
        return "There is no text to add."
    if len(text) > MAX_APPEND_CHARS:
        return f"That is too much text to add at once (max {MAX_APPEND_CHARS} characters)."
    preview = " ".join(text.split())
    preview = preview if len(preview) <= 80 else preview[:77] + "..."
    # Look before asking, so the user is only asked about a real change.
    try:
        target = resolve_in_sandbox(ctx.guard.folder, path)
    except PermissionDenied:
        target = None  # the Guard below refuses it and writes it to the log
    if target is not None:
        if not target.is_file():
            return f"File not found: {path}. Use write_note to create a new file."
        if target.suffix.lower() not in APPENDABLE:
            return f"Can only add text to plain-text files ({', '.join(sorted(APPENDABLE))})."
    # The Guard checks the permission and the path, then asks the user.
    safe_path = ctx.guard.check(
        "append_to_file", path, "modify", action=f'add "{preview}" to the end of'
    )
    old = safe_path.read_text(encoding="utf-8", errors="replace")
    separator = "" if not old or old.endswith("\n") else "\n"
    with open(safe_path, "a", encoding="utf-8") as f:
        f.write(separator + text.rstrip("\n") + "\n")
    return f"Added {len(text)} characters to the end of {path}"


SEARCH_FILES = Tool(
    name="search_files",
    description="Search all files in the folder for lines containing the given words.",
    permission="read",
    func=search_files,
    parameters={"query": "the words to look for"},
)

READ_FILE = Tool(
    name="read_file",
    description="Read the full text of one file in the folder.",
    permission="read",
    func=read_file,
    parameters={"path": "path of the file, relative to the folder, e.g. notes/week1.md"},
)

WRITE_NOTE = Tool(
    name="write_note",
    description="Save text (e.g. a summary) as a new markdown file in the folder.",
    permission="write",
    func=write_note,
    parameters={
        "filename": "name for the new file, e.g. summary.md",
        "content": "the text to save",
    },
)

APPEND_TO_FILE = Tool(
    name="append_to_file",
    description=(
        "Add text to the end of an existing text file in the folder "
        "(e.g. a new entry in a log or a to-do list). The user must approve it."
    ),
    permission="modify",
    func=append_to_file,
    parameters={
        "path": "path of the file, relative to the folder, e.g. notes/todo.md",
        "text": "the text to add at the end",
    },
)
