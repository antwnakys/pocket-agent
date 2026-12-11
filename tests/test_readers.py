"""Tests for the file readers in readers.py.

The .xlsx/.pptx/.odt/.epub files in tests/data were made with the real
programs' libraries (openpyxl, python-pptx, odfpy, ebooklib), so these tests
check that our small standard-library readers understand real files.
"""

import zipfile
from pathlib import Path

import pytest

from pocket_agent import ingest, readers
from pocket_agent.ingest import chunk_document, iter_files

from .conftest import fake_embed, make_pdf

DATA = Path(__file__).parent / "data"


def test_xlsx_sheets_become_sections_with_labelled_rows():
    [(page, text)] = readers.read_file(DATA / "parts.xlsx")
    assert page is None
    assert "# Parts" in text and "# Contacts" in text
    assert "part: Pump A | price: 120 | in stock: TRUE" in text
    assert "part: Filter B | price: 15.5 | in stock: FALSE" in text
    assert "name: Maria | phone: 555-0101" in text
    # A cell under an empty header still gets a label.
    assert "column 4: lonely cell" in text


def test_pptx_slides_become_pages_with_title_headings():
    pages = readers.read_file(DATA / "briefing.pptx")
    assert [number for number, _ in pages] == [1, 2]
    assert pages[0][1].startswith("# Safety briefing")
    assert "Wear gloves at all times" in pages[0][1]
    assert "Replace filter every 500 hours" in pages[1][1]


def test_odt_headings_keep_their_level():
    [(_, text)] = readers.read_file(DATA / "rules.odt")
    assert text == (
        "# Engine room\n\nKeep the doors closed.\n\n"
        "## Fire safety\n\nExtinguishers are checked monthly."
    )


def test_epub_chapters_in_reading_order_without_the_contents_page():
    [(_, text)] = readers.read_file(DATA / "stories.epub")
    assert text.index("# The storm") < text.index("# The harbour")
    assert "They reached port at dawn." in text
    assert "Sea Stories" not in text  # the table-of-contents page is skipped


def test_spreadsheet_chunks_know_their_sheet():
    pieces = chunk_document(readers.read_file(DATA / "parts.xlsx"), ".xlsx", 500, 50)
    sections = {piece.section for piece in pieces}
    assert sections == {"Parts", "Contacts"}


def test_iter_files_finds_the_new_formats(tmp_path):
    for name in ["parts.xlsx", "briefing.pptx", "rules.odt", "stories.epub"]:
        (tmp_path / name).write_bytes((DATA / name).read_bytes())
    found = {p.name for p in iter_files(tmp_path, max_bytes=10_000_000)}
    assert found == {"parts.xlsx", "briefing.pptx", "rules.odt", "stories.epub"}


def test_ingest_new_formats(config, docs):
    for name in ["parts.xlsx", "briefing.pptx"]:
        (docs / name).write_bytes((DATA / name).read_bytes())
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert not result.failed and not result.empty
    assert "parts.xlsx" in ingest.load_index(config)["files"]


def test_broken_zip_is_reported_not_crashing(config, docs):
    (docs / "broken.xlsx").write_bytes(b"PK\x03\x04 not really a zip")
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert list(result.failed) == ["broken.xlsx"]


def test_huge_zip_member_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "big.odt"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("content.xml", "<a>" + "x" * 5000 + "</a>")
    monkeypatch.setattr(readers, "MAX_MEMBER_BYTES", 1000)
    with pytest.raises(ValueError, match="too large"):
        readers.read_file(path)


def test_scanned_pdf_pages_use_ocr_when_available(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, ["Typed page", ""])  # the second page has no text layer
    calls = []
    monkeypatch.setattr(readers, "ocr_available", lambda: True)
    monkeypatch.setattr(
        readers, "ocr_pdf_page", lambda p, index: calls.append(index) or "Scanned words"
    )
    pages = readers.read_file(path)
    assert pages == [(1, "Typed page"), (2, "Scanned words")]
    assert calls == [1]  # only the empty page was sent to OCR


def test_ocr_is_skipped_when_not_installed_or_turned_off(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    make_pdf(path, [""])
    monkeypatch.setattr(readers, "ocr_pdf_page", lambda p, i: pytest.fail("OCR was called"))
    monkeypatch.setattr(readers, "ocr_available", lambda: False)
    assert readers.read_file(path) == [(1, "")]
    monkeypatch.setattr(readers, "ocr_available", lambda: True)
    assert readers.read_file(path, ocr=False) == [(1, "")]


def test_srt_keeps_only_the_spoken_text(tmp_path):
    path = tmp_path / "lecture.srt"
    path.write_text(
        "\ufeff1\r\n00:00:01,000 --> 00:00:04,000\r\n<i>Welcome</i> to the course.\r\n\r\n"
        "2\r\n00:00:04,500 --> 00:00:08,000\r\n{\\an8}Today we cover\r\n"
        "pump <b>maintenance</b>.\r\n\r\n"
        "3\r\n00:00:08,500 --> 00:00:10,000\r\n2024 was a busy year.\r\n",
        encoding="utf-8",
        newline="",  # write the \r\n as given; text mode on Windows would make it \r\r\n
    )
    [(page, text)] = readers.read_file(path)
    assert page is None
    assert text == "Welcome to the course. Today we cover pump maintenance. 2024 was a busy year."


def test_vtt_drops_the_header_notes_styles_and_cue_names(tmp_path):
    path = tmp_path / "talk.vtt"
    path.write_text(
        "WEBVTT - Safety talk\nKind: captions\n\n"
        "NOTE\nThis file was checked by hand.\n\n"
        "STYLE\n::cue { color: yellow }\n\n"
        "intro\n00:01.000 --> 00:04.000 align:start position:10%\n"
        "<v Maria>Wear <c.loud>gloves</c> at all times.\n\n"
        "01:00:04.500 --> 01:00:08.000\nReplace the filter<00:00:06.000> every 500 hours.\n",
        encoding="utf-8",
    )
    [(_, text)] = readers.read_file(path)
    assert text == "Wear gloves at all times. Replace the filter every 500 hours."


def test_subtitles_become_paragraphs_and_repeated_lines_are_kept_once(tmp_path):
    path = tmp_path / "long.srt"
    lines = ["line 1", "line 1", *(f"line {n}" for n in range(2, 13))]
    path.write_text(
        "\n\n".join(
            f"{n}\n00:00:{n:02},000 --> 00:00:{n:02},900\n{line}" for n, line in enumerate(lines, 1)
        ),
        encoding="utf-8",
    )
    paragraphs = readers.read_subtitles(path).split("\n\n")
    assert paragraphs == [
        " ".join(f"line {n}" for n in range(1, 11)),
        "line 11 line 12",
    ]
    assert readers.read_subtitles(path, cues_per_paragraph=12).count("\n\n") == 0


def test_subtitle_files_are_indexed(config, docs):
    (docs / "talk.srt").write_text(
        "1\n00:00:01,000 --> 00:00:04,000\nPump pressure is 3 bar.\n", encoding="utf-8"
    )
    assert ".srt" in readers.SUPPORTED_EXTENSIONS and ".vtt" in readers.SUPPORTED_EXTENSIONS
    assert "talk.srt" in ingest.ingest(config, embed_fn=fake_embed).added


def test_old_imports_from_ingest_still_work():
    assert ingest.read_file is readers.read_file
    assert ".xlsx" in ingest.SUPPORTED_EXTENSIONS


def test_rtf_becomes_readable_text(tmp_path):
    # Written like WordPad writes it: cp1252 text with control words, groups
    # and both kinds of escape.
    rtf = (
        r"{\rtf1\ansi\deff0{\fonttbl{\f0 Calibri;}{\f1 Times New Roman;}}"
        r"{\colortbl ;\red255\green0\blue0;}"
        r"{\stylesheet{\s0 Normal;}}"
        r"{\*\generator WordPad;}"
        r"Hello, world!\par "
        r"Accents: caf\'e9, na\'efve, and caf\u233?.\par "
        r"{\b bold} and {\i italic} stay readable.\line "
        r"Escaped braces: \{ and \} and \\ and \~nbsp."
        r"}"
    )
    path = tmp_path / "notes.rtf"
    path.write_text(rtf, encoding="cp1252")
    [(page, text)] = readers.read_file(path)
    assert page is None
    assert "Hello, world!" in text
    assert "Accents: café, naïve, and café." in text
    assert "bold and italic stay readable." in text
    assert "Escaped braces: { and } and \\ and \u00a0nbsp." in text
    # Metadata groups leave nothing behind.
    assert "fonttbl" not in text and "colortbl" not in text and "generator" not in text
    # \par and \line become newlines.
    assert text.splitlines()[0] == "Hello, world!"
    assert text.splitlines()[1] == "Accents: café, naïve, and café."
    assert text.splitlines()[2] == "bold and italic stay readable."


def test_rtf_file_is_listed_as_supported(tmp_path):
    path = tmp_path / "empty.rtf"
    path.write_text("{\\rtf1 }", encoding="cp1252")
    assert [(None, "")] == readers.read_file(path)


def test_scanned_pdfs_are_read_again_once_ocr_is_installed(config, docs, monkeypatch):
    make_pdf(docs / "scan.pdf", [""])
    monkeypatch.setattr(readers, "ocr_available", lambda: False)
    first = ingest.ingest(config, embed_fn=fake_embed)
    assert first.empty == ["scan.pdf"]
    assert ingest.ingest(config, embed_fn=fake_embed).empty == []  # no point retrying
    assert not ingest.scan_changes(config)

    # The user installs OCR: the scan (and only the scan) is read again.
    monkeypatch.setattr(readers, "ocr_available", lambda: True)
    monkeypatch.setattr(readers, "ocr_pdf_page", lambda path, index: "Pump pressure 3 bar")
    assert ingest.scan_changes(config).changed == ["scan.pdf"]
    second = ingest.ingest(config, embed_fn=fake_embed)
    assert second.updated == ["scan.pdf"] and second.empty == []
    assert ingest.ingest(config, embed_fn=fake_embed).updated == []
