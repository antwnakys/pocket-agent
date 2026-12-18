"""Tests for the app (app.py): setup API, agents, chat, and its protections."""

import http.client
import json
import threading

import pytest

from pocket_agent_ai import config as cfg
from pocket_agent_ai import hardware, llm
from pocket_agent_ai.app import apply_settings, create_app_server

from .conftest import fake_embed


@pytest.fixture
def fake_ollama(monkeypatch):
    models = ["llama3.2:latest", "nomic-embed-text:latest"]
    monkeypatch.setattr(llm, "list_models", lambda: list(models))
    monkeypatch.setattr(llm, "embed", lambda texts, model, kind="document": fake_embed(texts))
    monkeypatch.setattr(
        llm, "chat_stream", lambda model, messages, options=None: iter(["Paris ", "[1]."])
    )

    def pull(model, on_progress=None):
        for done in (0, 50, 100):
            on_progress("downloading", done, 100)
        models.append(model if ":" in model else model + ":latest")

    monkeypatch.setattr(llm, "pull", pull)
    return models


@pytest.fixture
def app(fake_ollama, tmp_path):
    picked = {"folder": None}
    server, state = create_app_server(port=0, picker=lambda: (picked["folder"], ""))
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    server.picked = picked
    yield server, state
    server.shutdown()
    server.server_close()


def call(server, path, body=None, token=None, method="POST", host=None):
    """One request. Returns (status, parsed body or list of NDJSON events)."""
    port = server.server_address[1]
    state_token = token if token is not None else server.RequestHandlerClass.state.token
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {"Host": host or f"127.0.0.1:{port}", "X-Token": state_token}
    data = None
    if method == "POST":
        data = json.dumps(body or {}).encode()
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=data, headers=headers)
    response = connection.getresponse()
    text = response.read().decode()
    if response.getheader("Content-Type", "").startswith("application/x-ndjson"):
        return response.status, [json.loads(line) for line in text.splitlines() if line]
    try:
        return response.status, json.loads(text)
    except ValueError:
        return response.status, text


def create(server, docs, name="docs-agent", **extra):
    request = {"folder": str(docs), "name": name, "template": "qa", "model": "llama3.2"}
    request.update(extra)
    return call(server, "/api/agents/create", request)


# --- the page and its protections ---------------------------------------------


def test_page_is_served_with_token_and_security_headers(app):
    server, state = app
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
    response = connection.getresponse()
    page = response.read().decode()
    assert response.status == 200 and state.token in page and "{{" not in page
    assert "default-src 'none'" in response.getheader("Content-Security-Policy")
    assert call(server, "/app.js", method="GET")[0] == 200
    assert call(server, "/app.css", method="GET")[0] == 200


def test_api_needs_the_token_and_the_right_host(app):
    server, _ = app
    assert call(server, "/api/state", token="wrong")[0] == 403
    assert call(server, "/api/state", token="")[0] == 403
    assert call(server, "/api/state", host="evil.example")[0] == 403
    assert call(server, "/api/state")[0] == 200


def test_page_never_uses_innerhtml():
    from pocket_agent_ai.app import static_text

    script = static_text("app.js")
    assert "innerHTML" not in script and "outerHTML" not in script
    assert "insertAdjacentHTML" not in script and "eval(" not in script


# --- setup ---------------------------------------------------------------------


def test_system_report(app):
    server, _ = app
    status, data = call(server, "/api/system")
    assert status == 200
    assert data["ollama"]["running"] is True
    assert data["ollama"]["chat_models"] == ["llama3.2:latest"]
    assert data["recommendation"]["model"] in [m.name for m in hardware.CHAT_MODELS]
    assert data["install"]["download"].startswith("https://ollama.com/")
    assert "custom" not in data["templates"] and "clinic" in data["templates"]


def test_server_down_is_reported(app, monkeypatch):
    server, _ = app

    def refuse():
        raise ConnectionError("refused")

    monkeypatch.setattr(llm, "list_models", refuse)
    status, data = call(server, "/api/server", {"provider": "ollama"})
    assert status == 200 and data["running"] is False and "Ollama" in data["message"]


def test_pull_streams_progress(app, fake_ollama):
    server, _ = app
    status, events = call(server, "/api/pull", {"model": "qwen2.5:7b"})
    assert status == 200
    assert [e["done"] for e in events if e["type"] == "progress"] == [0, 50, 100]
    assert events[-1] == {"type": "done"}
    assert "qwen2.5:7b" in fake_ollama


@pytest.mark.parametrize("bad", ["", "rm -rf /", "a" * 200, "../etc"])
def test_pull_refuses_odd_model_names(app, bad):
    server, _ = app
    assert call(server, "/api/pull", {"model": bad})[0] == 400


def test_pull_failure_is_reported(app, monkeypatch):
    server, _ = app

    def broken(model, on_progress=None):
        raise RuntimeError("disk full")

    monkeypatch.setattr(llm, "pull", broken)
    _, events = call(server, "/api/pull", {"model": "llama3.2"})
    assert events[-1]["type"] == "error" and "disk full" in events[-1]["text"]


def test_folder_picker_and_check(app, docs, tmp_path):
    server, _ = app
    assert call(server, "/api/pick-folder")[1] == {"folder": None, "problem": ""}
    server.picked["folder"] = str(docs)
    assert call(server, "/api/pick-folder")[1]["folder"] == str(docs)

    status, data = call(server, "/api/check-folder", {"folder": str(docs)})
    assert data["ok"] and data["files"] == 2 and data["suggested_name"] == "docs"
    _, data = call(server, "/api/check-folder", {"folder": str(tmp_path / "missing")})
    assert not data["ok"] and "not found" in data["problem"]


def test_create_agent_streams_indexing_then_lists_it(app, docs):
    server, _ = app
    status, events = create(server, docs)
    assert status == 200
    assert any(e["type"] == "progress" for e in events)
    assert events[-1]["type"] == "done" and "2 added" in events[-1]["summary"]
    _, state = call(server, "/api/state")
    assert [a["name"] for a in state["agents"]] == ["docs-agent"]
    assert state["agents"][0]["files"] == 2
    assert cfg.load_config("docs-agent").permission == "read"


def test_create_agent_refuses_bad_input_and_never_overwrites(app, docs, tmp_path):
    server, _ = app
    assert create(server, docs, name="bad name")[0] == 400
    assert create(server, tmp_path / "missing")[0] == 400
    assert create(server, docs, template="nope")[0] == 400
    assert create(server, docs, model="")[0] == 400
    create(server, docs)
    status, data = create(server, docs)  # same name again
    assert status == 400 and "already exists" in data["error"]


def test_custom_instructions_make_a_custom_template(app, docs):
    server, _ = app
    create(server, docs, instructions="Answer like a pirate.")
    config = cfg.load_config("docs-agent")
    assert config.template == "custom" and config.system_prompt == "Answer like a pirate."


# --- chat and agent actions ----------------------------------------------------


def test_ask_streams_answer_sources_and_passages(app, docs):
    server, _ = app
    create(server, docs)
    status, events = call(server, "/api/agents/docs-agent/ask", {"question": "capital of France?"})
    assert status == 200
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Paris [1]."
    done = events[-1]
    assert done["type"] == "done" and done["sources"] == ["france.md"]
    assert "Paris is the capital" in done["passages"][0]["text"]


def test_unknown_agent_and_action(app, docs):
    server, _ = app
    assert call(server, "/api/agents/nobody/ask", {"question": "hi"})[0] == 404
    create(server, docs)
    assert call(server, "/api/agents/docs-agent/explode")[0] == 404
    assert call(server, "/api/agents/docs-agent/ask", {"question": " "})[0] == 400


def test_modify_is_always_refused_in_the_app(app, docs):
    server, state = app
    create(server, docs)
    running = state.agent(cfg.load_config("docs-agent"))
    assert running.agent.guard.confirm_fn("append_to_file: add x to france.md") is False


def test_settings_read_change_and_validate(app, docs):
    server, state = app
    create(server, docs)
    path = "/api/agents/docs-agent/settings"
    _, settings = call(server, path)
    assert settings["template"] == "qa" and "clinic" in settings["templates"]

    call(server, "/api/agents/docs-agent/ask", {"question": "France?"})  # load the agent
    assert "docs-agent" in state.running
    status, settings = call(server, path, {"changes": {"rerank": True, "template": "manual"}})
    assert status == 200 and settings["rerank"] is True
    assert settings["system_prompt"] == cfg.TEMPLATES["manual"]
    assert "docs-agent" not in state.running  # reloaded with the new settings next time

    for bad in (
        {"folder": "/"},  # not editable here
        {"top_k": 0},
        {"temperature": "hot"},
        {"tools": "yes"},
        {"permission": "delete"},
    ):
        status, data = call(server, path, {"changes": bad})
        assert status == 400, bad
    assert cfg.load_config("docs-agent").folder == str(docs.resolve())


def test_update_and_reset(app, docs):
    server, _ = app
    create(server, docs)
    (docs / "new.md").write_text("A brand new note about Rome.")
    status, events = call(server, "/api/agents/docs-agent/update")
    assert events[-1]["type"] == "done" and "1 added" in events[-1]["summary"]
    assert call(server, "/api/agents/docs-agent/reset")[1] == {"ok": True}


def test_delete_needs_the_name_typed(app, docs):
    server, _ = app
    create(server, docs)
    assert call(server, "/api/agents/docs-agent/delete", {"confirm": "nope"})[0] == 400
    assert cfg.list_agents() == ["docs-agent"]
    assert call(server, "/api/agents/docs-agent/delete", {"confirm": "docs-agent"})[0] == 200
    assert cfg.list_agents() == []
    assert (docs / "france.md").exists()  # the documents are never touched


def test_apply_settings_keeps_types(config):
    updated = apply_settings(config, {"top_k": 8, "max_distance": 1, "temperature": 0})
    assert updated.top_k == 8 and isinstance(updated.max_distance, float)


# --- the folder window helper --------------------------------------------------


def test_picker_command_normal_and_packaged(monkeypatch):
    import sys

    from pocket_agent_ai import folder_picker

    assert folder_picker.picker_command()[1:] == ["-m", "pocket_agent_ai.folder_picker"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert folder_picker.picker_command()[1:] == ["--pick-folder"]


@pytest.mark.parametrize(
    "returncode, stdout, expected",
    [(0, "/home/me/docs\n", ("/home/me/docs", "")), (0, "\n", (None, ""))],
)
def test_pick_folder_results(monkeypatch, returncode, stdout, expected):
    from pocket_agent_ai import folder_picker

    class Done:
        pass

    done = Done()
    done.returncode, done.stdout = returncode, stdout
    monkeypatch.setattr(folder_picker.subprocess, "run", lambda *a, **k: done)
    assert folder_picker.pick_folder() == expected


def test_pick_folder_without_a_window_system(monkeypatch):
    from pocket_agent_ai import folder_picker

    class Done:
        returncode, stdout = 2, ""

    monkeypatch.setattr(folder_picker.subprocess, "run", lambda *a, **k: Done())
    folder, problem = folder_picker.pick_folder()
    assert folder is None and "Type the path" in problem
