"""Get the text out of files.

read_file(path) returns a list of (page_number, text). Page numbers are used
for PDFs (pages) and PowerPoint files (slides); other formats return a single
entry with page_number None.

Headings are turned into markdown headings ("# Title") wherever the format
has them (Word, HTML, EPUB, OpenDocument, spreadsheet sheet names), so the
chunker can follow the document's structure.

Office formats (.xlsx, .pptx, .odt) and .epub are zip files full of XML or
HTML; they are read with Python's standard library (no extra packages).
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

# Plain text files we read as they are.
TEXT_EXTENSIONS = {
    ".txt", ".text", ".md", ".markdown", ".rst", ".org", ".log", ".tex",
    ".json", ".yaml", ".yml", ".xml", ".ini", ".toml",
}  # fmt: skip
# Zip-based formats (and PDF): never checked for "binary" content.
CONTAINER_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".epub"}
# Files that need some work to get the text out.
SPECIAL_EXTENSIONS = CONTAINER_EXTENSIONS | {".html", ".htm", ".csv", ".tsv", ".srt", ".vtt", ".rtf"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | SPECIAL_EXTENSIONS

# Refuse to unpack a single zip member bigger than this ("zip bomb" guard).
MAX_MEMBER_BYTES = 200 * 1024 * 1024

Pages = list[tuple[int | None, str]]


def read_file(path: Path, ocr: bool = True) -> Pages:
    """Return the text of a file as a list of (page_number, text).

    With ocr=True, PDF pages without a text layer (scans) are run through
    OCR, if the optional OCR packages are installed (see ocr_available()).
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in TEXT_EXTENSIONS:
        return [(None, path.read_text(encoding="utf-8", errors="replace"))]
    if suffix in {".html", ".htm"}:
        return [(None, html_to_markdown(path.read_text(encoding="utf-8", errors="replace")))]
    if suffix in {".csv", ".tsv"}:
        return [(None, table_to_text(path, delimiter="\t" if suffix == ".tsv" else ","))]
    if suffix in {".srt", ".vtt"}:
        return [(None, read_subtitles(path))]
    if suffix == ".pdf":
        return read_pdf(path, ocr=ocr)
    if suffix == ".docx":
        return [(None, read_docx(path))]
    if suffix == ".xlsx":
        return [(None, read_xlsx(path))]
    if suffix == ".pptx":
        return read_pptx(path)
    if suffix == ".odt":
        return [(None, read_odt(path))]
    if suffix == ".epub":
        return [(None, read_epub(path))]
    if suffix == ".rtf":
        return [(None, read_rtf(path))]
    raise ValueError(f"Unsupported file type: {path.suffix}")


# ---------------------------------------------------------------------------
# PDF (+ optional OCR)
# ---------------------------------------------------------------------------


def read_pdf(path: Path, ocr: bool = True) -> Pages:
    from pypdf import PdfReader  # imported here so startup stays fast

    reader = PdfReader(path)
    pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    if ocr and any(not text.strip() for _, text in pages) and ocr_available():
        pages = [
            (number, text if text.strip() else ocr_pdf_page(path, number - 1))
            for number, text in pages
        ]
    return pages


_ocr_ready: bool | None = None


def ocr_available() -> bool:
    """True if pytesseract, pypdfium2 and the tesseract program are installed.

    Install with:  pip install "pocket-agent-ai[ocr]"  plus the Tesseract program
    (e.g. `sudo apt install tesseract-ocr`, `brew install tesseract`).
    """
    global _ocr_ready
    if _ocr_ready is None:
        try:
            import pypdfium2  # noqa: F401
            import pytesseract

            pytesseract.get_tesseract_version()  # fails if the program is missing
            _ocr_ready = True
        except Exception:
            _ocr_ready = False
    return _ocr_ready


def ocr_pdf_page(path: Path, index: int) -> str:
    """Render one PDF page as an image and read its text with Tesseract."""
    import pypdfium2
    import pytesseract

    document = pypdfium2.PdfDocument(str(path))
    try:
        image = document[index].render(scale=300 / 72).to_pil()  # about 300 dpi
        return pytesseract.image_to_string(image)
    except Exception:
        return ""
    finally:
        document.close()


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------


def read_docx(path: Path) -> str:
    import docx

    document = docx.Document(str(path))
    lines = []
    for paragraph in document.paragraphs:
        # Turn Word headings into markdown headings, so chunking can use them.
        style = paragraph.style.name if paragraph.style is not None else ""
        level = style.removeprefix("Heading ").strip()
        if style.startswith("Heading ") and level.isdigit() and paragraph.text.strip():
            lines.append("#" * min(int(level), 6) + " " + paragraph.text.strip())
        else:
            lines.append(paragraph.text)
    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------


class _HTMLText(HTMLParser):
    """Collects the visible text of a web page, keeping headings and paragraphs."""

    BLOCKS = {"p", "div", "br", "li", "tr", "section", "article", "table", "ul", "ol"}
    SKIP = {"script", "style", "noscript", "head", "svg"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.skipping:
            # Keep one space at the edges: "the <b>oil</b> weekly" -> "the oil weekly"
            lead = " " if data[:1].isspace() else ""
            tail = " " if data[-1:].isspace() else ""
            self.parts.append(lead + " ".join(data.split()) + tail)


def html_to_markdown(html: str) -> str:
    """The readable text of an HTML page, with <h1>.. turned into # headings."""
    parser = _HTMLText()
    parser.feed(html)
    text = "".join(parser.parts)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------------------
# Tables: CSV/TSV and Excel
# ---------------------------------------------------------------------------


def rows_to_text(rows: list[list[str]], rows_per_paragraph: int = 10) -> str:
    """A table as text: every row says which column each value is from.

    name,price          ->   name: Pump A | price: 120
    Pump A,120

    so a chunk from the middle of a big table still makes sense on its own.
    """
    rows = [row for row in rows if any(str(c).strip() for c in row)]
    if not rows:
        return ""
    header, body = rows[0], rows[1:]
    lines = []
    for row in body:
        cells = [
            f"{header[i] if i < len(header) and str(header[i]).strip() else f'column {i + 1}'}: "
            f"{str(value).strip()}"
            for i, value in enumerate(row)
            if str(value).strip()
        ]
        lines.append(" | ".join(cells))
    paragraphs = [
        "\n".join(lines[i : i + rows_per_paragraph])
        for i in range(0, len(lines), rows_per_paragraph)
    ]
    return "\n\n".join(paragraphs) if paragraphs else " | ".join(map(str, header))


def table_to_text(path: Path, delimiter: str = ",", rows_per_paragraph: int = 10) -> str:
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        rows = list(csv.reader(f, delimiter=delimiter))
    return rows_to_text(rows, rows_per_paragraph)


# ---------------------------------------------------------------------------
# Subtitles (.srt, .vtt)
# ---------------------------------------------------------------------------

# "00:01:02,000 --> 00:01:05,000" (.srt) or "01:02.000 --> 01:05.000 align:start" (.vtt).
_CUE_TIMING = re.compile(r"^(\d+:)?\d{1,2}:\d{2}[.,]\d{3}\s+-->\s")
# <i>, </b>, <c.yellow>, <v Maria>, <00:01:02.500> and the {\an8} codes of some .srt files.
_CUE_TAG = re.compile(r"<[^>\n]*>|\{\\[^}\n]*\}")
# WebVTT blocks that hold no speech.
_VTT_BLOCKS = ("WEBVTT", "NOTE", "STYLE", "REGION")


def read_subtitles(path: Path, cues_per_paragraph: int = 10) -> str:
    """The spoken text of an .srt or .vtt file, without numbers, timings and tags.

    A subtitle is a fragment of a sentence, so the cues are joined into
    paragraphs of a few at a time; that gives the chunker and the reader
    whole sentences instead of one short line per chunk.
    """
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    cues: list[str] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = [line.strip() for line in block.strip().split("\n")]
        if lines[0].startswith(_VTT_BLOCKS):
            continue
        timing = next((i for i, line in enumerate(lines) if _CUE_TIMING.match(line)), None)
        if timing is not None:
            # Whatever comes before the timing line is the cue's number or name.
            lines = lines[timing + 1 :]
        cue = " ".join(" ".join(_CUE_TAG.sub("", line).split()) for line in lines).strip()
        # Captions that scroll repeat the previous line; keep it once.
        if cue and (not cues or cue != cues[-1]):
            cues.append(cue)
    return "\n\n".join(
        " ".join(cues[i : i + cues_per_paragraph]) for i in range(0, len(cues), cues_per_paragraph)
    )


def _member(archive: zipfile.ZipFile, name: str) -> bytes:
    """Read one file from a zip, refusing absurdly large ones."""
    info = archive.getinfo(name)
    if info.file_size > MAX_MEMBER_BYTES:
        raise ValueError(f"{name} inside the file is too large to read")
    return archive.read(name)


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    return ElementTree.fromstring(_member(archive, name))


def _local(tag: str) -> str:
    """'{namespace}row' -> 'row' (we don't care about XML namespaces)."""
    return tag.rsplit("}", 1)[-1]


def _children(element, name: str):
    return [child for child in element if _local(child.tag) == name]


def _texts(element, name: str = "t") -> str:
    """All text of the <t> elements below `element`, joined."""
    return "".join(e.text or "" for e in element.iter() if _local(e.tag) == name)


def _column_index(reference: str) -> int:
    """'C7' -> 2 (columns counted from 0)."""
    letters = re.match(r"[A-Z]+", reference or "")
    if not letters:
        return 0
    index = 0
    for char in letters.group():
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def read_xlsx(path: Path) -> str:
    """Every sheet becomes a '# Sheet name' section with labelled rows."""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = _xml(archive, "xl/sharedStrings.xml")
            shared = [_texts(item) for item in root if _local(item.tag) == "si"]

        # Sheet names and their files, in workbook order.
        workbook = _xml(archive, "xl/workbook.xml")
        rels = _xml(archive, "xl/_rels/workbook.xml.rels")
        targets = {r.get("Id"): r.get("Target", "") for r in rels}
        sheets = []
        for sheet in workbook.iter():
            if _local(sheet.tag) != "sheet":
                continue
            rel_id = next((v for k, v in sheet.attrib.items() if _local(k) == "id"), None)
            target = targets.get(rel_id, "")
            target = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            sheets.append((sheet.get("name", "Sheet"), posixpath.normpath(target)))

        parts = []
        for name, target in sheets:
            if target not in names:
                continue
            rows = []
            for row in _xml(archive, target).iter():
                if _local(row.tag) != "row":
                    continue
                values: dict[int, str] = {}
                for cell in _children(row, "c"):
                    kind = cell.get("t", "")
                    if kind == "inlineStr":
                        value = _texts(cell)
                    else:
                        v = next((c.text for c in cell if _local(c.tag) == "v"), None)
                        if v is None:
                            continue
                        if kind == "s" and v.isdigit() and int(v) < len(shared):
                            value = shared[int(v)]
                        elif kind == "b":
                            value = "TRUE" if v == "1" else "FALSE"
                        else:
                            value = v
                    values[_column_index(cell.get("r", ""))] = value
                if values:
                    rows.append([values.get(i, "") for i in range(max(values) + 1)])
            text = rows_to_text(rows)
            if text:
                parts.append(f"# {name}\n\n{text}")
        return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# PowerPoint (.pptx)
# ---------------------------------------------------------------------------


def read_pptx(path: Path) -> Pages:
    """One entry per slide: (slide_number, "# Title\\n\\nbody text")."""
    with zipfile.ZipFile(path) as archive:
        slides = [n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        slides.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        pages: Pages = []
        for number, name in enumerate(slides, start=1):
            root = _xml(archive, name)
            title, body = "", []
            for shape in root.iter():
                if _local(shape.tag) != "sp":
                    continue
                is_title = any(
                    _local(e.tag) == "ph" and e.get("type") in {"title", "ctrTitle"}
                    for e in shape.iter()
                )
                paragraphs = [
                    _texts(p) for p in shape.iter() if _local(p.tag) == "p" and _texts(p).strip()
                ]
                if is_title and not title:
                    title = " ".join(paragraphs)
                else:
                    body.extend(paragraphs)
            heading = f"# {title}\n\n" if title else ""
            pages.append((number, heading + "\n\n".join(body)))
        return pages


# ---------------------------------------------------------------------------
# OpenDocument text (.odt)
# ---------------------------------------------------------------------------


def read_odt(path: Path) -> str:
    """Paragraphs and headings (text:h with an outline level) of an .odt file."""
    with zipfile.ZipFile(path) as archive:
        root = _xml(archive, "content.xml")
    lines = []
    for element in root.iter():
        kind = _local(element.tag)
        if kind not in {"p", "h"}:
            continue
        text = "".join(element.itertext()).strip()
        if not text:
            continue
        if kind == "h":
            level = next(
                (v for k, v in element.attrib.items() if _local(k) == "outline-level"), "1"
            )
            lines.append("#" * min(int(level) if level.isdigit() else 1, 6) + " " + text)
        else:
            lines.append(text)
    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# E-books (.epub)
# ---------------------------------------------------------------------------


def read_epub(path: Path) -> str:
    """The chapters of an e-book, in reading order, as markdown-ish text."""
    with zipfile.ZipFile(path) as archive:
        container = _xml(archive, "META-INF/container.xml")
        rootfile = next(
            (e.get("full-path") for e in container.iter() if _local(e.tag) == "rootfile"), None
        )
        if not rootfile:
            raise ValueError("Not a valid EPUB (no rootfile)")
        opf = _xml(archive, rootfile)
        base = posixpath.dirname(rootfile)
        # Skip the table-of-contents page ("nav"); it only repeats chapter titles.
        manifest = {
            item.get("id"): item.get("href", "")
            for item in opf.iter()
            if _local(item.tag) == "item" and "nav" not in (item.get("properties") or "").split()
        }
        order = [e.get("idref") for e in opf.iter() if _local(e.tag) == "itemref"]
        names = set(archive.namelist())
        chapters = []
        for idref in order:
            href = manifest.get(idref)
            if not href:
                continue
            member = posixpath.normpath(posixpath.join(base, href.split("#")[0]))
            if member not in names:
                continue
            html = io.TextIOWrapper(
                io.BytesIO(_member(archive, member)), encoding="utf-8", errors="replace"
            ).read()
            text = html_to_markdown(html)
            if text:
                chapters.append(text)
        return "\n\n".join(chapters)


# ---------------------------------------------------------------------------
# RTF
# ---------------------------------------------------------------------------

# RTF destinations that hold metadata or binary, never readable text.
_RTF_SKIP_DESTINATIONS = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "themedata",
    "colorschememapping", "datastore", "generator",
}

# Control words that map to visible characters or line breaks.
_RTF_TEXT_CONTROLS = {
    "par": "\n",
    "line": "\n",
    "tab": "\t",
    "emdash": "\u2014",
    "endash": "\u2013",
    "bullet": "\u2022",
    "lquote": "\u2018",
    "rquote": "\u2019",
    "ldblquote": "\u201c",
    "rdblquote": "\u201d",
}


def read_rtf(path: Path) -> str:
    r"""Return the readable text of an RTF file.

    RTF is mostly control words (\b, \par), groups in braces
    ({\fonttbl ...}, {\*\generator ...}) and escapes (\'e9, \u233?).
    Keep the text, resolve the escapes, drop everything else. It does not
    need to understand every RTF feature.
    """
    data = path.read_bytes()
    # \'hh is a hex byte escape; resolve it before decoding so the bytes
    # decode together with the rest of the content.
    data = re.sub(
        rb"\\'([0-9a-fA-F]{2})",
        lambda m: bytes([int(m.group(1), 16)]),
        data,
    )
    text = data.decode("cp1252", errors="replace")
    # \uNNNN? is a signed UTF-16 code unit plus a fallback character. A
    # positive value replaces both; a negative value denotes the fallback,
    # which is already in the text.
    text = re.sub(
        r"\\u(-?\d+)(.)?",
        lambda m: chr(int(m.group(1))) if int(m.group(1)) > 0 else (m.group(2) or ""),
        text,
    )

    out = []

    def control_word_at(i):
        """The control word starting at text[i] (text[i] == '\\'), or None."""
        j = i + 1
        if j < len(text) and not text[j].isalpha():
            return None  # escaped punctuation, handled by the caller
        start = j
        while j < len(text) and text[j].isalpha():
            j += 1
        return text[start:j].lower() if j > start else None

    def skip_group(i):
        """Return the index just past the closing brace of the group at i."""
        depth = 1
        i += 1
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        return i

    def walk(i, end):
        while i < end:
            char = text[i]
            if char == "{":
                # A destination group holds metadata or binary data.
                word = control_word_at(i + 1)
                starred = i + 2 <= end and text[i + 1 : i + 3] == "\\*"
                close = skip_group(i)
                if not starred and word not in _RTF_SKIP_DESTINATIONS:
                    walk(i + 1, close - 1)
                i = close
            elif char == "}":
                return
            elif char == "\\":
                if i + 1 >= end:
                    return
                next_char = text[i + 1]
                if next_char == "~":
                    out.append("\u00a0")
                    i += 2
                    continue
                word = control_word_at(i)
                if word is None:
                    # Escaped punctuation: the character after the backslash.
                    out.append(next_char)
                    i += 2
                    continue
                if word in _RTF_TEXT_CONTROLS:
                    out.append(_RTF_TEXT_CONTROLS[word])
                # Consume the control word, its numeric argument if any, and
                # its optional single space delimiter.
                j = i + 1 + len(word)
                while j < len(text) and text[j].isdigit():
                    j += 1
                if j < len(text) and text[j] == " ":
                    j += 1
                i = j
            else:
                out.append(char)
                i += 1

    walk(0, len(text))
    result = "".join(out)
    result = "\n".join(line.rstrip() for line in result.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", result).strip()
