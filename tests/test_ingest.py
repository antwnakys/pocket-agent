import os

import docx

from pocket_agent_ai import ingest
from pocket_agent_ai.ingest import chunk_text, iter_files, read_file

from .conftest import fake_embed, make_pdf, symlink_or_skip

MB = 1024 * 1024


# --- finding files -----------------------------------------------------------


def test_iter_files_finds_supported_files(docs):
    found = [p.relative_to(docs).as_posix() for p in iter_files(docs, MB)]
    assert found == ["france.md", "sub/pets.txt"]


def test_iter_files_skips_hidden_binary_big_and_unsupported(docs):
    (docs / ".secret.md").write_text("hidden")
    (docs / ".git").mkdir()
    (docs / ".git" / "notes.md").write_text("inside a hidden folder")
    (docs / "image.png").write_bytes(b"\x89PNG")
    (docs / "fake.txt").write_bytes(b"abc\x00def")  # binary pretending to be text
    (docs / "huge.txt").write_text("x" * 2000)
    found = {p.name for p in iter_files(docs, max_bytes=1000)}
    assert found == {"france.md", "pets.txt"}


def test_iter_files_skips_symlinks_that_escape(docs, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("private stuff")
    symlink_or_skip(outside, docs / "link.md")
    found = {p.name for p in iter_files(docs, MB)}
    assert "link.md" not in found


# --- reading files -----------------------------------------------------------


def test_read_text_file(docs):
    assert read_file(docs / "france.md") == [(None, docs.joinpath("france.md").read_text())]


def test_read_docx(tmp_path):
    path = tmp_path / "letter.docx"
    document = docx.Document()
    document.add_paragraph("Hello from Word")
    document.add_paragraph("Second paragraph")
    document.save(path)
    assert read_file(path) == [(None, "Hello from Word\n\nSecond paragraph")]


def test_read_pdf_keeps_page_numbers(tmp_path):
    path = tmp_path / "manual.pdf"
    make_pdf(path, ["First page text", "Second page text"])
    pages = read_file(path)
    assert [p for p, _ in pages] == [1, 2]
    assert "Second page text" in pages[1][1]


# --- chunking ----------------------------------------------------------------


def test_chunk_short_text_is_one_chunk():
    assert chunk_text("one two three", 800, 80) == ["one two three"]


def test_chunk_empty_text():
    assert chunk_text("   \n ", 800, 80) == []


def test_chunks_have_overlap_and_cover_everything():
    words = [f"w{i}" for i in range(100)]
    # 20 tokens ~ 15 words per chunk, 4 tokens ~ 3 words overlap
    chunks = chunk_text(" ".join(words), chunk_tokens=20, overlap_tokens=4)
    assert all(len(c.split()) <= 15 for c in chunks)
    assert chunks[0].split()[-3:] == chunks[1].split()[:3]  # overlap
    covered = {w for c in chunks for w in c.split()}
    assert covered == set(words)


# --- full ingest -------------------------------------------------------------


def test_ingest_adds_then_skips_unchanged(config):
    first = ingest.ingest(config, embed_fn=fake_embed)
    assert sorted(first.added) == ["france.md", "sub/pets.txt"]
    assert ingest.open_collection(config).count() == 2

    second = ingest.ingest(config, embed_fn=fake_embed)
    assert second.added == [] and second.updated == []
    assert second.unchanged == 2


def test_ingest_only_reembeds_changed_files(config, docs):
    ingest.ingest(config, embed_fn=fake_embed)
    calls = []

    def counting_embed(texts):
        calls.append(texts)
        return fake_embed(texts)

    (docs / "france.md").write_text("Paris is big. Lyon is smaller.")
    result = ingest.ingest(config, embed_fn=counting_embed)
    assert result.updated == ["france.md"]
    assert len(calls) == 1 and "Lyon" in calls[0][0]


def test_touched_but_same_content_is_not_reembedded(config, docs):
    ingest.ingest(config, embed_fn=fake_embed)
    path = docs / "france.md"
    os.utime(path, (1, 1))  # change modification time only

    def failing_embed(texts):
        raise AssertionError("should not embed again")

    result = ingest.ingest(config, embed_fn=failing_embed)
    assert result.unchanged == 2


def test_ingest_removes_deleted_files(config, docs):
    ingest.ingest(config, embed_fn=fake_embed)
    (docs / "sub" / "pets.txt").unlink()
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert result.removed == ["sub/pets.txt"]
    assert ingest.open_collection(config).count() == 1


def test_broken_file_does_not_stop_ingest(config, docs):
    (docs / "broken.pdf").write_bytes(b"%PDF-1.4 this is not really a pdf")
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert "broken.pdf" in result.failed
    assert sorted(result.added) == ["france.md", "sub/pets.txt"]


def test_example_folder_ingests(tmp_path):
    from pathlib import Path

    from pocket_agent_ai.config import AgentConfig

    examples = Path(__file__).parent.parent / "examples" / "sample-docs"
    config = AgentConfig(name="demo", folder=str(examples), model="m")
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert len(result.added) == 3 and not result.failed


# --- structure-aware chunking ---------------------------------------------------

from pocket_agent_ai.ingest import chunk_document, pack_paragraphs, scan_changes, split_sections  # noqa: E402


def test_split_sections_follows_headings():
    text = (
        "# Manual\n\nIntro.\n\n## Cleaning\n\nWash it.\n\n"
        "## Descaling\n\nUse vinegar.\n\n# Other\n\nX"
    )
    assert split_sections(text) == [
        ("Manual", "Intro."),
        ("Manual › Cleaning", "Wash it."),
        ("Manual › Descaling", "Use vinegar."),
        ("Other", "X"),
    ]


def test_headings_inside_code_blocks_are_ignored():
    text = "# Real\n\n```\n# not a heading\n```"
    assert [s for s, _ in split_sections(text)] == ["Real"]


def test_paragraphs_and_tables_stay_together():
    table = "| a | b |\n|---|---|\n| 1 | 2 |"
    chunks = pack_paragraphs(f"First paragraph.\n\n{table}", 500, 50)
    assert chunks == [f"First paragraph.\n\n{table}"]


def test_full_chunks_start_a_new_chunk_with_overlap():
    paragraphs = ["short one", "word " * 20, "word " * 20]
    chunks = pack_paragraphs("\n\n".join(paragraphs), chunk_tokens=40, overlap_tokens=4)
    assert len(chunks) == 2
    assert len(chunks[1].split()) == 20  # last paragraph too long to repeat as overlap


def test_chunk_document_keeps_page_and_section():
    pieces = chunk_document([(1, "# Title\n\nHello"), (2, "World")], True, 500, 50)
    assert [(p.page, p.section, p.text) for p in pieces] == [
        (1, "Title", "Hello"),
        (2, "", "World"),
    ]


def test_docx_headings_become_sections(tmp_path):
    path = tmp_path / "doc.docx"
    document = docx.Document()
    document.add_heading("Safety", level=1)
    document.add_paragraph("Wear gloves.")
    document.save(path)
    assert read_file(path) == [(None, "# Safety\n\nWear gloves.")]


def test_section_is_stored_and_embedded_with_file_name(config, docs):
    (docs / "manual.md").write_text("# Descaling\n\nUse vinegar every 2 months.")
    embedded = []

    def recording_embed(texts):
        embedded.extend(texts)
        return fake_embed(texts)

    ingest.ingest(config, embed_fn=recording_embed)
    assert "manual.md › Descaling\n\nUse vinegar every 2 months." in embedded
    stored = ingest.open_collection(config).get(where={"source": "manual.md"})
    assert stored["metadatas"][0]["section"] == "Descaling"
    assert stored["documents"][0] == "Use vinegar every 2 months."


def test_changing_settings_rebuilds_the_index(config):
    ingest.ingest(config, embed_fn=fake_embed)
    config.chunk_size = 300
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert result.rebuilt and len(result.added) == 2
    assert ingest.open_collection(config).count() == 2  # no old chunks left


def test_scan_changes(config, docs):
    assert scan_changes(config).settings_changed  # never ingested
    ingest.ingest(config, embed_fn=fake_embed)
    assert not scan_changes(config)
    (docs / "new.md").write_text("new")
    (docs / "france.md").write_text("changed content here")
    (docs / "sub" / "pets.txt").unlink()
    changes = scan_changes(config)
    assert (changes.new, changes.changed, changes.deleted) == (
        ["new.md"],
        ["france.md"],
        ["sub/pets.txt"],
    )
    assert changes.count == 3


# --- more file types --------------------------------------------------------------


def test_read_html_keeps_headings_and_drops_scripts(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><head><title>x</title><style>p{color:red}</style></head><body>"
        "<h1>Pump guide</h1><p>Check the <b>oil</b> weekly.</p>"
        "<script>alert('hi')</script><h2>Errors</h2><ul><li>E1: low oil</li></ul>"
        "</body></html>"
    )
    ((_, text),) = read_file(path)
    assert text == "# Pump guide\n\nCheck the oil weekly.\n\n## Errors\n\nE1: low oil"
    sections = [s for s, _ in split_sections(text)]
    assert sections == ["Pump guide", "Pump guide › Errors"]


def test_read_csv_labels_every_value(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_text("part,price,stock\nPump A,120,3\nFilter B,15,\n")
    ((_, text),) = read_file(path)
    assert text == "part: Pump A | price: 120 | stock: 3\npart: Filter B | price: 15"


def test_big_csv_is_split_into_paragraphs(tmp_path):
    path = tmp_path / "big.tsv"
    path.write_text("n\tsquare\n" + "".join(f"{i}\t{i * i}\n" for i in range(25)))
    ((_, text),) = read_file(path)
    assert text.count("\n\n") == 2  # 25 rows -> 3 paragraphs of up to 10


def test_other_text_formats_are_found(docs):
    (docs / "config.yaml").write_text("pump: on")
    (docs / "data.json").write_text('{"a": 1}')
    (docs / "photo.jpg").write_bytes(b"\xff\xd8")
    found = {p.name for p in iter_files(docs, MB)}
    assert {"config.yaml", "data.json"} <= found and "photo.jpg" not in found
