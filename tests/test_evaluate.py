"""The eval command and empty-file warnings."""

import json

import pytest
from typer.testing import CliRunner

from pocket_agent_ai import ingest, llm
from pocket_agent_ai.agent import Agent
from pocket_agent_ai.cli import app
from pocket_agent_ai.evaluate import Case, first_match, load_cases, run_eval

from .conftest import fake_embed

runner = CliRunner()

QUESTIONS = """
- question: capital of France Eiffel
  expect_source: france.md
  expect_answer: Paris
- question: dogs long walks park
  expect_source: [nothing-like-this.md, pets.txt]
- question: zebra quantum xylophone
  expect_not_found: true
"""


def test_load_cases(tmp_path):
    path = tmp_path / "q.yaml"
    path.write_text(QUESTIONS)
    cases = load_cases(path)
    assert cases[0] == Case("capital of France Eiffel", ["france.md"], "Paris", False)
    assert cases[1].expect_source == ["nothing-like-this.md", "pets.txt"]
    assert cases[2].expect_not_found


@pytest.mark.parametrize("text", ["", "just a string", "- answer: no question"])
def test_load_cases_rejects_bad_files(tmp_path, text):
    path = tmp_path / "q.yaml"
    path.write_text(text)
    with pytest.raises(ValueError):
        load_cases(path)


def test_first_match():
    labels = ["a.md › Intro", "b.pdf, page 2 › Errors"]
    assert first_match(labels, ["errors"]) == 2
    assert first_match(labels, ["zzz"]) is None


def test_run_eval_scores(config, tmp_path):
    ingest.ingest(config, embed_fn=fake_embed)
    path = tmp_path / "q.yaml"
    path.write_text(QUESTIONS)
    agent = Agent(config, embed_fn=fake_embed, chat_fn=lambda m: iter(["It is Paris [1]."]))
    report = run_eval(agent, load_cases(path), answers=True)
    assert report.hit_rate == 1.0
    assert report.mrr == 1.0
    assert report.not_found_accuracy == 1.0
    assert report.answer_accuracy == 1.0  # "Paris" found + not-found question answered NOT_FOUND
    assert all(r.passed for r in report.results)
    assert agent.history == []  # eval doesn't leave a conversation behind


def test_eval_command(monkeypatch, docs, tmp_path):
    monkeypatch.setattr(llm, "list_models", lambda: ["llama3.2:latest", "nomic-embed-text:latest"])
    monkeypatch.setattr(llm, "embed", lambda texts, model, kind="document": fake_embed(texts))
    runner.invoke(app, ["new", str(docs), "-n", "notes", "-y"])
    path = tmp_path / "q.yaml"
    path.write_text(QUESTIONS)

    result = runner.invoke(app, ["eval", "notes", str(path)])
    assert result.exit_code == 0, result.output
    assert "Hit rate" in result.output and "3/3 questions passed" in result.output

    result = runner.invoke(app, ["eval", "notes", str(path), "--json"])
    data = json.loads(result.output)
    assert data["scores"]["hit_rate"] == 1.0 and len(data["cases"]) == 3

    path.write_text("- question: capital of France\n  expect_source: missing.md\n")
    result = runner.invoke(app, ["eval", "notes", str(path), "--fail-under", "0.5"])
    assert result.exit_code == 1

    result = runner.invoke(app, ["eval", "notes", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 1 and "Can't read" in result.output


def test_empty_files_are_reported(config, docs, tmp_path):
    from .conftest import make_pdf

    make_pdf(docs / "scan.pdf", [""])  # a page with no text, like a scan
    (docs / "blank.md").write_text("   \n")
    result = ingest.ingest(config, embed_fn=fake_embed)
    assert sorted(result.empty) == ["blank.md", "scan.pdf"]
    assert "2 without text" in result.summary()
