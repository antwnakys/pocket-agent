"""Shared test helpers.

The tests never talk to a real Ollama: `fake_embed` turns text into a simple
"bag of words" vector, which is enough to make similar texts end up close
together in the vector database.
"""

import hashlib
import math

import pytest

from pocket_agent_ai.config import AgentConfig

DIMENSIONS = 64


def fake_embed(texts):
    vectors = []
    for text in texts:
        vector = [0.0] * DIMENSIONS
        vector[0] = 0.01  # small constant so no vector is all zeros
        for word in text.lower().split():
            word = word.strip(".,!?:;\"'()")
            if word:
                index = 1 + int(hashlib.md5(word.encode()).hexdigest(), 16) % (DIMENSIONS - 1)
                vector[index] += 1.0
        length = math.sqrt(sum(v * v for v in vector))
        vectors.append([v / length for v in vector])
    return vectors


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Every test gets its own empty data folder instead of ~/.pocket-agent."""
    home = tmp_path / "home"
    monkeypatch.setenv("POCKET_AGENT_HOME", str(home))
    return home


@pytest.fixture
def docs(tmp_path):
    """A small folder of user documents."""
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "france.md").write_text("Paris is the capital of France. It has the Eiffel Tower.")
    (folder / "sub").mkdir()
    (folder / "sub" / "pets.txt").write_text("Cats sleep a lot. Dogs like long walks in the park.")
    return folder


@pytest.fixture
def config(docs):
    return AgentConfig(name="test-agent", folder=str(docs), model="fake-model")


def make_pdf(path, pages):
    """Write a tiny valid PDF with one line of text per page."""
    objects = ["<</Type/Catalog/Pages 2 0 R>>"]
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(f"<</Type/Pages/Kids[{kids}]/Count {len(pages)}>>")
    font_id = 3 + 2 * len(pages)
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET"
        objects.append(
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 200]/Contents {4 + 2 * i} 0 R"
            f"/Resources<</Font<</F1 {font_id} 0 R>>>>>>"
        )
        objects.append(f"<</Length {len(stream)}>>\nstream\n{stream}\nendstream")
    objects.append("<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")

    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


@pytest.fixture(autouse=True)
def default_model_server():
    """Every test starts talking to (fake) Ollama, whatever the last test chose."""
    from pocket_agent_ai import llm

    llm.connect("ollama", "")
    yield
    llm.connect("ollama", "")


def symlink_or_skip(target, link):
    """Make a symlink, or skip the test where that's not allowed (e.g. Windows
    without developer mode)."""
    import os

    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this system doesn't allow creating symlinks")
