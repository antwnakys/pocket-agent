"""Tests for `pocket-agent export` / `import` (share.py)."""

import zipfile

import pytest
from typer.testing import CliRunner

from pocket_agent_ai import config as cfg
from pocket_agent_ai import ingest
from pocket_agent_ai.agent import Agent
from pocket_agent_ai.cli import app
from pocket_agent_ai.share import check_member, export_agent, import_agent

from .conftest import fake_embed

runner = CliRunner()


@pytest.fixture
def indexed(config):
    """An agent with settings, an index and a log."""
    cfg.save_config(config)
    ingest.ingest(config, embed_fn=fake_embed)
    (config.home / "actions.log").write_text('{"tool": "read_file"}\n')
    return config


def test_export_contains_the_index_but_not_the_log_or_documents(indexed, tmp_path):
    target = tmp_path / "out.zip"
    count = export_agent(indexed, target)
    names = zipfile.ZipFile(target).namelist()
    assert count == len(names)
    assert "agent.yaml" in names and "index.json" in names
    assert any(n.startswith("db/") for n in names)
    assert "actions.log" not in names
    assert not any("france.md" in n for n in names)
    assert not (tmp_path / "out.zip.partial").exists()


def test_round_trip_to_a_new_name_and_folder(indexed, tmp_path, docs):
    target = tmp_path / "out.zip"
    export_agent(indexed, target)
    moved = tmp_path / "moved-docs"
    docs.rename(moved)  # "another computer": the documents live elsewhere now

    imported = import_agent(target, folder=str(moved), name="copy")
    assert imported.name == "copy" and imported.folder == str(moved.resolve())
    assert cfg.load_config("copy").folder == str(moved.resolve())

    # The index came along: questions work without embedding anything again.
    agent = Agent(imported, embed_fn=fake_embed, chat_fn=lambda m: iter(["ok"]))
    assert agent.retrieve("capital of France")[0].source == "france.md"
    # And an update finds nothing to re-embed (same content, new modified times).
    result = ingest.ingest(imported, embed_fn=lambda texts: pytest.fail("re-embedded"))
    assert not result.added and not result.updated


def test_import_refuses_existing_names_and_missing_folders(indexed, tmp_path, docs):
    target = tmp_path / "out.zip"
    export_agent(indexed, target)
    with pytest.raises(ValueError, match="already exists"):
        import_agent(target)
    with pytest.raises(ValueError, match="--folder"):
        docs.rename(tmp_path / "gone")
        import_agent(target, name="other")
    assert cfg.list_agents() == ["test-agent"]  # nothing half-imported


@pytest.mark.parametrize(
    "bad",
    ["../evil.txt", "/etc/passwd", "db/../../evil", "C:/x", "db\\..\\..\\evil", "secret.txt", ""],
)
def test_unsafe_zip_paths_are_refused(bad):
    with pytest.raises(ValueError):
        check_member(bad)


def test_zip_slip_writes_nothing(tmp_path):
    target = tmp_path / "evil.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("agent.yaml", "name: evil\nfolder: /tmp\nmodel: x\n")
        archive.writestr("db/../../../escaped.txt", "gotcha")
    with pytest.raises(ValueError, match="Unsafe"):
        import_agent(target, folder=str(tmp_path))
    assert not list(tmp_path.rglob("escaped.txt"))
    assert cfg.list_agents() == []


def test_symlinks_in_the_zip_are_refused(tmp_path):
    target = tmp_path / "link.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("agent.yaml", "name: a\nfolder: /tmp\nmodel: x\n")
        link = zipfile.ZipInfo("db/link")
        link.external_attr = (0o120777) << 16
        archive.writestr(link, "/etc/passwd")
    with pytest.raises(ValueError, match="Links"):
        import_agent(target, folder=str(tmp_path))


def test_not_a_zip(tmp_path):
    path = tmp_path / "x.zip"
    path.write_text("hello")
    with pytest.raises(ValueError, match="not a zip"):
        import_agent(path)


def test_cli_export_and_import(indexed, tmp_path, docs, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["export", "test-agent"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "test-agent.zip").exists()
    assert "Saved" in result.output

    # Refuses to overwrite without --force.
    assert runner.invoke(app, ["export", "test-agent"]).exit_code == 1
    assert runner.invoke(app, ["export", "test-agent", "--force"]).exit_code == 0

    result = runner.invoke(
        app, ["import", "test-agent.zip", "--name", "twin", "--folder", str(docs)]
    )
    assert result.exit_code == 0, result.output
    assert "Imported agent twin" in result.output
    assert cfg.list_agents() == ["test-agent", "twin"]

    result = runner.invoke(app, ["import", "test-agent.zip"])  # same name again
    assert result.exit_code == 1 and "already exists" in result.output
