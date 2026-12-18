"""Tests for the file readers in readers.py.

The .xlsx/.pptx/.odt/.epub files in tests/data were made with the real
programs' libraries (openpyxl, python-pptx, odfpy, ebooklib), so these tests
check that our small standard-library readers understand real files.
parts.ods and briefing.odp are parts.xlsx and briefing.pptx saved in the
OpenDocument formats by LibreOffice 24.2 (soffice --headless --convert-to).
"""

import json
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

from pocket_agent_ai import ingest, readers
from pocket_agent_ai.ingest import chunk_document, iter_files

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


def test_xlsx_dates_and_times_are_shown_as_dates():
    # Excel stores dates as numbers; the cell's format says how to show them.
    # dates.xlsx has a custom "dd/mm/yyyy" date, a built-in "h:mm" time, a custom
    # date with time, and a percentage, which must stay a number.
    [(_, text)] = readers.read_file(DATA / "dates.xlsx")
    assert text == (
        "# Service log\n\n"
        "job: Descale | date: 2026-03-01 | start: 14:30 | done at: 2026-03-01 15:45"
        " | cost: 49.9 | discount: 0.1\n"
        "job: Pump swap | date: 2026-04-15 | start: 09:05 | done at: 2026-04-15 11:00"
        " | cost: 120 | discount: 0"
    )
    # The same sheet in a workbook that counts days from 1904 (old Mac Excel).
    assert readers.read_file(DATA / "dates-1904.xlsx") == [(None, text)]


@pytest.mark.parametrize(
    "code, kind",
    [
        ("dd/mm/yyyy", "date"),
        ("[$-409]mmmm d, yyyy", "date"),
        ("mmm", "date"),
        ("h:mm AM/PM", "time"),
        ("[h]:mm", "time"),
        ("mm:ss", "time"),
        ("yyyy-mm-dd hh:mm", "datetime"),
        ("0.00%", ""),
        ('#,##0.00 "days"', ""),
        ("[Red]0.00", ""),
        ("0.00E+00", ""),
        ("@", ""),
    ],
)
def test_excel_number_formats_that_are_dates(code, kind):
    assert readers._date_format_kind(code) == kind


def test_ods_sheets_read_the_same_as_the_xlsx_they_were_saved_from():
    [(page, text)] = readers.read_file(DATA / "parts.ods")
    assert page is None
    assert "# Parts" in text and "# Contacts" in text
    assert "part: Pump A | price: 120 | in stock: TRUE" in text
    assert "part: Filter B | price: 15.5 | in stock: FALSE" in text
    assert "name: Maria | phone: 555-0101" in text
    # Two empty rows and three empty cells come before this one.
    assert "column 4: lonely cell" in text
    assert [(page, text)] == readers.read_file(DATA / "parts.xlsx")


def test_odp_slides_become_pages_with_title_headings():
    pages = readers.read_file(DATA / "briefing.odp")
    assert [number for number, _ in pages] == [1, 2]
    assert pages[0][1].startswith("# Safety briefing")
    assert "Wear gloves at all times" in pages[0][1]
    assert pages[1][1] == (
        "# Pump maintenance\n\nCheck oil weekly\n\nReplace filter every 500 hours"
    )
    assert pages == readers.read_file(DATA / "briefing.pptx")


def _odf(path, body):
    namespaces = " ".join(
        f'xmlns:{prefix}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"'
        for prefix, name in [
            ("office", "office"),
            ("table", "table"),
            ("text", "text"),
            ("draw", "drawing"),
            ("presentation", "presentation"),
        ]
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "content.xml",
            f"<office:document-content {namespaces}><office:body>{body}"
            "</office:body></office:document-content>",
        )
    return path


def test_ods_repeated_cells_and_rows(tmp_path):
    def cell(text, repeat=1):
        return (
            f'<table:table-cell table:number-columns-repeated="{repeat}">'
            f"<text:p>{text}</text:p></table:table-cell>"
        )

    empty_to_the_edge = '<table:table-cell table:number-columns-repeated="16381"/>'
    path = _odf(
        tmp_path / "repeats.ods",
        '<office:spreadsheet><table:table table:name="Stock">'
        f"<table:table-row>{cell('part')}{cell('bin')}{cell('shelf')}{empty_to_the_edge}"
        "</table:table-row>"
        # The same value in two columns, and the same row twice.
        f'<table:table-row table:number-rows-repeated="2">{cell("Valve")}{cell("A", 2)}'
        f"{empty_to_the_edge}</table:table-row>"
        # A sheet ends with one empty row repeated to the bottom of the grid.
        '<table:table-row table:number-rows-repeated="1048573">'
        '<table:table-cell table:number-columns-repeated="16384"/></table:table-row>'
        "</table:table></office:spreadsheet>",
    )
    text = readers.read_ods(path)
    assert text == ("# Stock\n\npart: Valve | bin: A | shelf: A\npart: Valve | bin: A | shelf: A")


def test_ods_cell_text_keeps_spaces_and_drops_comments(tmp_path):
    path = _odf(
        tmp_path / "cells.ods",
        '<office:spreadsheet><table:table table:name="Notes">'
        "<table:table-row><table:table-cell><text:p>note</text:p></table:table-cell>"
        "</table:table-row><table:table-row><table:table-cell>"
        "<office:annotation><text:p>reviewer comment</text:p></office:annotation>"
        '<text:p>two<text:s text:c="2"/>spaces</text:p><text:p>second line</text:p>'
        "</table:table-cell></table:table-row></table:table></office:spreadsheet>",
    )
    assert readers.read_ods(path) == "# Notes\n\nnote: two  spaces second line"


def test_odp_leaves_out_speaker_notes_and_handles_a_slide_without_title(tmp_path):
    path = _odf(
        tmp_path / "notes.odp",
        "<office:presentation>"
        '<draw:page draw:name="page1"><draw:frame presentation:class="outline">'
        "<draw:text-box><text:p>Only a body</text:p></draw:text-box></draw:frame>"
        '<presentation:notes><draw:frame presentation:class="notes"><draw:text-box>'
        "<text:p>Speaker note</text:p></draw:text-box></draw:frame></presentation:notes>"
        "</draw:page>"
        '<draw:page draw:name="page2"/>'
        "</office:presentation>",
    )
    assert readers.read_odp(path) == [(1, "Only a body"), (2, "")]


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
    names = [
        "parts.xlsx", "briefing.pptx", "rules.odt", "parts.ods", "briefing.odp", "stories.epub",
    ]  # fmt: skip
    for name in names:
        (tmp_path / name).write_bytes((DATA / name).read_bytes())
    found = {p.name for p in iter_files(tmp_path, max_bytes=10_000_000)}
    assert found == set(names)


def test_ingest_new_formats(config, docs):
    for name in ["parts.xlsx", "briefing.pptx", "parts.ods", "briefing.odp"]:
        (docs / name).write_bytes((DATA / name).read_bytes())
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert not result.failed and not result.empty
    files = ingest.load_index(config)["files"]
    assert {"parts.xlsx", "parts.ods", "briefing.odp"} <= set(files)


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


def write_rtf(path, rtf):
    path.write_bytes(rtf.encode("latin-1"))
    return path


def test_rtf_keeps_the_text_and_drops_the_formatting(tmp_path):
    # The shape TextEdit saves: tables of fonts and colours first, a backslash at each line end.
    path = write_rtf(
        tmp_path / "manual.rtf",
        "{\\rtf1\\ansi\\ansicpg1252\\cocoartf2822\n"
        "{\\fonttbl\\f0\\fswiss\\fcharset0 Helvetica;\\f1\\fswiss\\fcharset0 Helvetica-Bold;}\n"
        "{\\colortbl;\\red255\\green255\\blue255;}\n"
        "{\\*\\expandedcolortbl;;}\n"
        "\\pard\\tx566\\pardirnatural\\partightenfactor0\n\n"
        "\\f0\\fs24 \\cf0 Caf\\'e9 manual\\\n\\\n"
        "The \n\\f1\\b pump\n\\f0\\b0  runs at 3\\~bar \\{sealed\\}.}",
    )
    [(page, text)] = readers.read_file(path)
    assert page is None
    assert text == "Café manual\n\nThe pump runs at 3 bar {sealed}."


def test_rtf_paragraphs_tabs_and_unicode_escapes(tmp_path):
    # The shape WordPad saves: \par ends a paragraph, \uN? carries the character.
    path = write_rtf(
        tmp_path / "notes.rtf",
        "{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0\\fnil\\fcharset0 Calibri;}}\r\n"
        "{\\*\\generator Riched20 10.0}\\viewkind4\\uc1 \r\n"
        "\\pard\\f0\\fs22 Na\\'efve caf\\'e9\\par\r\n"
        "Costs \\u8364?10, \\b bold\\b0  text\\par\r\n"
        "A\\tab B \\emdash  \\uc0\\u55357 \\u56832  end\\par\r\n}\r\n",
    )
    assert readers.read_rtf(path) == "Naïve café\nCosts €10, bold text\nA\tB — 😀 end"


def test_rtf_other_code_pages_and_groups_that_are_not_text(tmp_path):
    cyrillic = write_rtf(
        tmp_path / "ru.rtf", "{\\rtf1\\ansi\\ansicpg1251 \\'cf\\'f0\\'e8\\'e2\\'e5\\'f2\\par ok}"
    )
    assert readers.read_rtf(cyrillic) == "Привет\nok"
    hidden = write_rtf(
        tmp_path / "hidden.rtf",
        "{\\rtf1\\ansi{\\info{\\title Secret title}{\\author Bob}}{\\stylesheet{\\s0 Normal;}}"
        "{\\header Page head}Body text{\\pict\\wmetafile8 0102030405}\\par end}",
    )
    assert readers.read_rtf(hidden) == "Body text\nend"


def test_rtf_hex_braces_negative_unicode_and_unknown_code_pages(tmp_path):
    def read(name, rtf):
        return readers.read_rtf(write_rtf(tmp_path / name, rtf))

    # A brace or backslash written as \'7b is text, not structure.
    assert read("hex.rtf", "{\\rtf1\\ansi Open \\'7b brace \\'7d and \\'5c done}") == (
        "Open { brace } and \\ done"
    )
    # Code points above 32767 are written as negative numbers.
    assert read("negative.rtf", "{\\rtf1\\ansi Bullet \\u-3913? item}") == "Bullet  item"
    assert read("greek.rtf", "{\\rtf1\\ansi\\ansicpg1253 \\'e3\\'e5\\'e9\\'e1}") == "γεια"
    # A code page Python doesn't know falls back to cp1252.
    assert read("unknown.rtf", "{\\rtf1\\ansi\\ansicpg99999 caf\\'e9}") == "café"


def test_rtf_files_are_indexed(config, docs):
    write_rtf(docs / "pump.rtf", "{\\rtf1\\ansi Pump pressure is 3 bar.\\par}")
    assert "pump.rtf" in ingest.ingest(config, embed_fn=fake_embed).added


def test_eml_starts_with_the_headers_then_the_plain_text(tmp_path):
    message = EmailMessage()
    message["From"] = "Maria Souza <maria@example.com>"
    message["To"] = "team@example.com"
    message["Date"] = "Mon, 02 Mar 2026 09:15:00 +0000"
    message["Subject"] = "Pump café maintenance"
    message.set_content("Hello,\n\nThe filter is replaced every 500 hours.\n")
    path = tmp_path / "plain.eml"
    path.write_bytes(message.as_bytes())
    [(page, text)] = readers.read_file(path)
    assert page is None
    assert text == (
        "From: Maria Souza <maria@example.com>\n"
        "To: team@example.com\n"
        "Date: Mon, 02 Mar 2026 09:15:00 +0000\n"
        "Subject: Pump café maintenance\n\n"
        "Hello,\n\nThe filter is replaced every 500 hours."
    )


def test_eml_with_only_html_becomes_markdown_and_attachments_are_skipped(tmp_path):
    message = EmailMessage()
    message["From"] = "maria@example.com"
    message["Subject"] = "Report"
    message.set_content("<h1>Results</h1><p>Pressure is <b>3 bar</b>.</p>", subtype="html")
    message.add_attachment(b"SECRET-ATTACHMENT", maintype="application", subtype="octet-stream")
    message.add_attachment("attached notes", filename="notes.txt")
    path = tmp_path / "report.eml"
    path.write_bytes(message.as_bytes())
    text = readers.read_eml(path)
    assert text.startswith("From: maria@example.com\nSubject: Report\n\n")
    assert "# Results" in text and "3 bar" in text and "<p>" not in text
    assert "SECRET-ATTACHMENT" not in text and "attached notes" not in text


def test_eml_prefers_the_plain_part_over_html(tmp_path):
    message = EmailMessage()
    message["Subject"] = "Both"
    message.set_content("The plain version.")
    message.add_alternative("<p>The <i>HTML</i> version.</p>", subtype="html")
    path = tmp_path / "both.eml"
    path.write_bytes(message.as_bytes())
    assert readers.read_eml(path) == "Subject: Both\n\nThe plain version."


def test_emails_are_indexed(config, docs):
    message = EmailMessage()
    message["Subject"] = "Pump"
    message.set_content("Pump pressure is 3 bar.")
    (docs / "pump.eml").write_bytes(message.as_bytes())
    assert "pump.eml" in ingest.ingest(config, embed_fn=fake_embed).added


def write_notebook(path, cells, **top):
    path.write_text(json.dumps({"nbformat": 4, "cells": cells, **top}), encoding="utf-8")


def test_ipynb_keeps_markdown_and_fences_code_without_outputs(tmp_path):
    path = tmp_path / "analysis.ipynb"
    write_notebook(
        path,
        [
            {"cell_type": "markdown", "source": ["# Pump analysis\n", "\n", "Pressure by hour."]},
            {
                "cell_type": "code",
                "source": ["import pandas as pd\n", "df = pd.read_csv('pumps.csv')"],
                "outputs": [{"data": {"image/png": "iVBORw0KGgoAAAANSUhEUg"}, "text": ["SECRET"]}],
            },
            {"cell_type": "code", "source": "   \n", "outputs": []},
            {"cell_type": "markdown", "source": "The peak is at **3 bar**."},
        ],
        metadata={"kernelspec": {"language": "python", "name": "python3"}},
    )
    [(page, text)] = readers.read_file(path)
    assert page is None
    assert text == (
        "# Pump analysis\n\nPressure by hour.\n\n"
        "```python\nimport pandas as pd\ndf = pd.read_csv('pumps.csv')\n```\n\n"
        "The peak is at **3 bar**."
    )
    assert "iVBORw0KGgo" not in text and "SECRET" not in text


def test_ipynb_code_with_backticks_and_no_language_stays_one_block(tmp_path):
    path = tmp_path / "docs.ipynb"
    write_notebook(path, [{"cell_type": "code", "source": 'print("""```not a fence```""")'}])
    assert readers.read_ipynb(path) == '````\nprint("""```not a fence```""")\n````'


def test_ipynb_in_the_old_worksheet_format(tmp_path):
    path = tmp_path / "old.ipynb"
    cells = [
        {"cell_type": "heading", "level": 2, "source": ["Results"]},
        {"cell_type": "code", "language": "python", "input": ["x = 1"]},
    ]
    path.write_text(json.dumps({"nbformat": 3, "worksheets": [{"cells": cells}]}), encoding="utf-8")
    assert readers.read_ipynb(path) == "## Results\n\n```\nx = 1\n```"


def test_notebooks_are_indexed_and_a_broken_one_is_reported(config, docs):
    write_notebook(
        docs / "notes.ipynb", [{"cell_type": "markdown", "source": "Pump pressure 3 bar"}]
    )
    (docs / "broken.ipynb").write_text("{not json", encoding="utf-8")
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert "notes.ipynb" in result.added
    assert "broken.ipynb" in result.failed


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
