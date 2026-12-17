"""Get the text out of files.

read_file(path) returns a list of (page_number, text). Page numbers are used
for PDFs (pages) and PowerPoint files (slides); other formats return a single
entry with page_number None.

Headings are turned into markdown headings ("# Title") wherever the format
has them (Word, HTML, EPUB, OpenDocument, spreadsheet sheet names), so the
chunker can follow the document's structure.

Office formats (.xlsx, .pptx, .odt, .ods, .odp) and .epub are zip files full of XML or
HTML; they are read with Python's standard library (no extra packages).
"""

from __future__ import annotations

import csv
import datetime
import email
import email.policy
import io
import json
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
CONTAINER_EXTENSIONS = {
    ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub",
}  # fmt: skip
# Files that need some work to get the text out.
SPECIAL_EXTENSIONS = CONTAINER_EXTENSIONS | {
    ".html", ".htm", ".csv", ".tsv", ".srt", ".vtt", ".ipynb", ".eml", ".rtf",
}  # fmt: skip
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
    if suffix == ".ipynb":
        return [(None, read_ipynb(path))]
    if suffix == ".eml":
        return [(None, read_eml(path))]
    if suffix == ".rtf":
        return [(None, read_rtf(path))]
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
    if suffix == ".ods":
        return [(None, read_ods(path))]
    if suffix == ".odp":
        return read_odp(path)
    if suffix == ".epub":
        return [(None, read_epub(path))]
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
# Rich Text Format (.rtf)
# ---------------------------------------------------------------------------

# One RTF token: \'e9, a control word such as \par or \u8364 (with its optional
# number and the one space that ends it), a control symbol such as \{, a brace,
# or a run of plain text.
_RTF_TOKEN = re.compile(
    r"\\'([0-9a-fA-F]{2})|\\([a-zA-Z]+)(-?\d+)? ?|\\([^a-zA-Z])|([{}])|([^\\{}]+)", re.DOTALL
)
# Groups that describe the document instead of being part of its text.
_RTF_SKIPPED_GROUPS = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "headerl",
    "headerr", "headerf", "footer", "footerl", "footerr", "footerf", "listtable",
    "listoverridetable", "generator", "themedata", "datastore", "xmlnstbl", "rsidtbl",
}  # fmt: skip
_RTF_WORD_TEXT = {
    "par": "\n", "line": "\n", "sect": "\n", "page": "\n", "row": "\n", "tab": "\t",
    "cell": " | ", "emdash": "\u2014", "endash": "\u2013", "bullet": "\u2022",
    "lquote": "\u2018", "rquote": "\u2019", "ldblquote": "\u201c", "rdblquote": "\u201d",
    "emspace": " ", "enspace": " ",
}  # fmt: skip
_RTF_SYMBOL_TEXT = {"~": " ", "_": "-", "\n": "\n", "\r": "\n"}


def read_rtf(path: Path) -> str:
    """The readable text of an RTF file (WordPad, TextEdit, older Word).

    RTF is text with formatting commands between braces and after backslashes.
    The commands are dropped and the text between them is kept, with a new
    line for every paragraph. This is not a full RTF reader; tables, for
    example, come out as lines of cells.
    """
    # RTF files are ASCII; other characters are written as \'e9 or \u233?.
    data = path.read_bytes().decode("latin-1")
    codepage = "cp1252"
    declared = re.search(r"\\ansicpg(\d+)", data)
    if declared:
        codepage = f"cp{declared.group(1)}"
    out: list[str] = []
    pending = bytearray()  # \'xx bytes waiting to be decoded together (two-byte characters)
    skipping = False  # inside a group whose text is not part of the document
    fallback = 1  # how many characters after \uN repeat it for old readers
    to_drop = 0  # of those, how many are still to be dropped
    stack: list[tuple[bool, int]] = []

    def flush() -> None:
        if pending:
            try:
                out.append(pending.decode(codepage, errors="replace"))
            except LookupError:
                out.append(pending.decode("cp1252", errors="replace"))
            pending.clear()

    for match in _RTF_TOKEN.finditer(data):
        hex_byte, word, number, symbol, brace, text = match.groups()
        if hex_byte:
            if to_drop:
                to_drop -= 1
            elif not skipping:
                pending.append(int(hex_byte, 16))
            continue
        flush()
        if brace == "{":
            stack.append((skipping, fallback))
        elif brace == "}":
            if stack:
                skipping, fallback = stack.pop()
            to_drop = 0
        elif symbol:
            if symbol == "*":
                skipping = True  # {\*\something ...}: an extension old readers may ignore
            elif to_drop:
                to_drop -= 1
            elif not skipping:
                out.append(_RTF_SYMBOL_TEXT.get(symbol, symbol if symbol in "\\{}" else ""))
        elif word:
            to_drop = 0
            if word in _RTF_SKIPPED_GROUPS:
                skipping = True
            elif word == "uc":
                fallback = int(number or 1)
            elif word == "u" and number:
                if not skipping:
                    code = int(number)
                    out.append(chr(code + 65536 if code < 0 else code))
                to_drop = fallback
            elif not skipping:
                out.append(_RTF_WORD_TEXT.get(word, ""))
        elif text:
            text = text.replace("\r", "").replace("\n", "")  # line ends in the file mean nothing
            if to_drop:
                text, to_drop = text[to_drop:], max(0, to_drop - len(text))
            if not skipping:
                out.append(text)
    flush()
    # Two halves of a character outside the basic plane arrive as two \u words.
    joined = "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", errors="replace")
    lines = [" ".join(line.split(" ")).strip() for line in joined.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------------------
# Saved emails (.eml)
# ---------------------------------------------------------------------------


def read_eml(path: Path) -> str:
    """A saved email: who it is from and to, the date and subject, then the message.

    The plain-text part is used when there is one, otherwise the HTML part is
    turned into markdown. Attachments are skipped.
    """
    with open(path, "rb") as f:
        message = email.message_from_binary_file(f, policy=email.policy.default)
    lines = [
        f"{name}: {' '.join(str(message[name]).split())}"
        for name in ("From", "To", "Date", "Subject")
        if message[name]
    ]
    part = message.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        try:
            body = part.get_content()
        except (LookupError, ValueError):
            # An unknown or wrong charset: read the bytes as well as they go.
            body = (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
        if part.get_content_type() == "text/html":
            body = html_to_markdown(body)
    return "\n".join(lines) + "\n\n" + body.replace("\r\n", "\n").strip()


# ---------------------------------------------------------------------------
# Jupyter notebooks (.ipynb)
# ---------------------------------------------------------------------------


def read_ipynb(path: Path) -> str:
    """The cells of a notebook in order: markdown as it is, code in fenced blocks.

    Outputs are skipped: they are often images or long tables, and the code
    and notes around them are what people search for.
    """
    notebook = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    if not isinstance(notebook, dict):
        raise ValueError("Not a Jupyter notebook")
    metadata = notebook.get("metadata") or {}
    language = (metadata.get("kernelspec") or {}).get("language") or (
        metadata.get("language_info") or {}
    ).get("name", "")
    # Notebooks older than format 4 keep their cells inside "worksheets".
    cells = notebook.get("cells") or [
        cell for sheet in notebook.get("worksheets") or [] for cell in sheet.get("cells") or []
    ]
    parts = []
    for cell in cells:
        source = cell.get("source", cell.get("input", ""))
        text = ("".join(source) if isinstance(source, list) else str(source)).strip()
        if not text:
            continue
        if cell.get("cell_type") == "code":
            # A longer fence than any run of backticks inside, so the block can't end early.
            longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
            fence = "`" * max(3, longest + 1)
            parts.append(f"{fence}{language}\n{text}\n{fence}")
        elif cell.get("cell_type") == "heading":
            parts.append("#" * int(cell.get("level", 1)) + " " + text)
        else:
            parts.append(text)
    return "\n\n".join(parts)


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


# Excel stores dates and times as numbers (days since 1900, with the time of
# day as the fraction); only the cell's number format says it is a date.
# Built-in formats 14-22 and 45-47 are dates and times.
_EXCEL_DATE_FORMATS = set(range(14, 23)) | {45, 46, 47}
# Built-in formats that show only the time of day.
_EXCEL_TIME_FORMATS = {18, 19, 20, 21, 45, 46, 47}


def _excel_date_styles(archive: zipfile.ZipFile, names: set[str]) -> dict[str, str]:
    """Which cell styles show dates: {style number: "date", "time" or "datetime"}.

    The style numbers are kept as text, as cells name them in their "s" attribute.
    """
    if "xl/styles.xml" not in names:
        return {}
    root = _xml(archive, "xl/styles.xml")
    # The workbook's own formats, such as "dd/mm/yyyy".
    custom = {
        f.get("numFmtId", ""): f.get("formatCode", "")
        for f in root.iter()
        if _local(f.tag) == "numFmt"
    }
    styles: dict[str, str] = {}
    cell_formats = next((e for e in root if _local(e.tag) == "cellXfs"), None)
    for number, xf in enumerate(_children(cell_formats, "xf") if cell_formats is not None else []):
        format_id = xf.get("numFmtId", "0")
        if format_id.isdigit() and int(format_id) in _EXCEL_DATE_FORMATS:
            styles[str(number)] = "time" if int(format_id) in _EXCEL_TIME_FORMATS else "date"
        elif format_id in custom:
            kind = _date_format_kind(custom[format_id])
            if kind:
                styles[str(number)] = kind
    return styles


def _date_format_kind(code: str) -> str:
    """What a custom format code like "dd/mm/yyyy hh:mm" shows.

    The answer is "date", "time", "datetime", or "" for a format that is not a date.
    """
    code = code.split(";")[0].lower()  # the format for positive numbers
    # Hours in brackets, as in "[h]:mm", are a duration: count them as time.
    code = re.sub(r"\[[hms]+\]", "h", code)
    # Drop text in quotes, escaped characters and [colours], which may contain letters.
    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code)
    has_date = bool(re.search(r"[dy]", code))
    has_time = bool(re.search(r"[hs]", code))
    if has_date and has_time:
        return "datetime"
    if has_date or (not has_time and "m" in code):  # "mmm" alone is a month
        return "date"
    return "time" if has_time else ""


def _excel_date(value: str, kind: str, base: datetime.datetime) -> str:
    """A date cell's number as text: "2026-03-01", "14:30" or "2026-03-01 14:30"."""
    try:
        # Round to the minute so 14:29:59.9999 (from float error) shows as 14:30.
        moment = base + datetime.timedelta(days=float(value), seconds=30)
    except (ValueError, OverflowError):  # not a number, or far outside the calendar
        return value
    formats = {"date": "%Y-%m-%d", "time": "%H:%M", "datetime": "%Y-%m-%d %H:%M"}
    return moment.strftime(formats[kind])


def read_xlsx(path: Path) -> str:
    """Every sheet becomes a '# Sheet name' section with labelled rows."""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = _xml(archive, "xl/sharedStrings.xml")
            shared = [_texts(item) for item in root if _local(item.tag) == "si"]
        date_styles = _excel_date_styles(archive, names)

        # Sheet names and their files, in workbook order.
        workbook = _xml(archive, "xl/workbook.xml")
        # Day 0 is 30 Dec 1899, or 1 Jan 1904 in workbooks from old Macs.
        uses_1904 = any(
            _local(e.tag) == "workbookPr" and e.get("date1904") in {"1", "true"} for e in workbook
        )
        base = datetime.datetime(1904, 1, 1) if uses_1904 else datetime.datetime(1899, 12, 30)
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
                        elif kind in {"", "n"} and cell.get("s", "0") in date_styles:
                            value = _excel_date(v, date_styles[cell.get("s", "0")], base)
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
# OpenDocument spreadsheets (.ods) and presentations (.odp)
# ---------------------------------------------------------------------------

# A sheet's last cell and row usually say "repeat me 16 000 times" to fill the grid.
# Repeats of cells that hold text are honoured up to this many; empty ones only move
# the column or row position.
MAX_ODF_REPEAT = 1000


def _attribute(element, name: str, default: str = "") -> str:
    return next((v for k, v in element.attrib.items() if _local(k) == name), default)


def _repeat(element, name: str) -> int:
    value = _attribute(element, name, "1")
    return int(value) if value.isdigit() and int(value) > 0 else 1


def _odf_text(element) -> str:
    """The text of one paragraph, with <text:s>, <text:tab> and <text:line-break> kept."""
    parts = [element.text or ""]
    for child in element:
        kind = _local(child.tag)
        if kind == "s":
            parts.append(" " * _repeat(child, "c"))
        elif kind == "tab":
            parts.append("\t")
        elif kind == "line-break":
            parts.append("\n")
        elif kind not in {"note", "annotation"}:
            parts.append(_odf_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _odf_paragraphs(element, skip: frozenset[str] = frozenset()) -> list[str]:
    """Non-empty paragraphs and headings below `element`, leaving out `skip` subtrees."""
    paragraphs = []
    for child in element:
        kind = _local(child.tag)
        if kind in skip:
            continue
        if kind in {"p", "h"}:
            text = _odf_text(child).strip()
            if text:
                paragraphs.append(text)
        else:
            paragraphs.extend(_odf_paragraphs(child, skip))
    return paragraphs


def read_ods(path: Path) -> str:
    """Every sheet becomes a '# Sheet name' section with labelled rows, like .xlsx."""
    with zipfile.ZipFile(path) as archive:
        root = _xml(archive, "content.xml")
    parts = []
    for table in root.iter():
        if _local(table.tag) != "table":
            continue
        rows: list[list[str]] = []
        for row in table.iter():
            if _local(row.tag) != "table-row":
                continue
            values: list[str] = []
            empty = 0  # empty cells seen since the last one with text
            for cell in row:
                if _local(cell.tag) not in {"table-cell", "covered-table-cell"}:
                    continue
                value = " ".join(_odf_paragraphs(cell, frozenset({"annotation"})))
                count = _repeat(cell, "number-columns-repeated")
                if not value:
                    empty += count
                    continue
                values.extend([""] * empty + [value] * min(count, MAX_ODF_REPEAT))
                empty = 0
            if values:
                count = min(_repeat(row, "number-rows-repeated"), MAX_ODF_REPEAT)
                rows.extend([values] * count)
        text = rows_to_text(rows)
        if text:
            parts.append(f"# {_attribute(table, 'name', 'Sheet')}\n\n{text}")
    return "\n\n".join(parts)


def read_odp(path: Path) -> Pages:
    """One entry per slide: (slide_number, "# Title\\n\\nbody text"). Notes are left out."""
    with zipfile.ZipFile(path) as archive:
        root = _xml(archive, "content.xml")
    slides = [
        page
        for presentation in root.iter()
        if _local(presentation.tag) == "presentation"
        for page in _children(presentation, "page")
    ]
    pages: Pages = []
    for number, slide in enumerate(slides, start=1):
        title, body = "", []
        for shape in slide:
            if _local(shape.tag) == "notes":
                continue
            paragraphs = _odf_paragraphs(shape, frozenset({"notes"}))
            if _attribute(shape, "class") == "title" and not title:
                title = " ".join(paragraphs)
            else:
                body.extend(paragraphs)
        heading = f"# {title}\n\n" if title else ""
        pages.append((number, heading + "\n\n".join(body)))
    return pages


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
