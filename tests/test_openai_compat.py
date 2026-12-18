"""Tests for provider "openai" (LM Studio, llama.cpp, ...) against a tiny local server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from typer.testing import CliRunner

from pocket_agent_ai import config as cfg
from pocket_agent_ai import llm, openai_compat
from pocket_agent_ai.cli import app

from .conftest import fake_embed

runner = CliRunner()


class FakeServer(BaseHTTPRequestHandler):
    """Answers like LM Studio would. Requests are stored in `self.server.seen`."""

    def log_message(self, *args):  # keep test output quiet
        pass

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            models = ["chat-model", "notools-model", "text-embedding-nomic-embed-text-v1.5"]
            self.reply(200, {"data": [{"id": m} for m in models]})
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body))
        if self.path == "/v1/embeddings":
            vectors = fake_embed(body["input"])
            data = [{"index": i, "embedding": v} for i, v in enumerate(vectors)]
            self.reply(200, {"data": list(reversed(data))})  # out of order on purpose
        elif self.path == "/v1/chat/completions":
            if body.get("tools") and body["model"] == "notools-model":
                self.reply(400, {"error": "This model does not support tools"})
            elif body.get("tools") and not any(m["role"] == "tool" for m in body["messages"]):
                call = {"name": "read_file", "arguments": json.dumps({"path": "france.md"})}
                message = {"content": "", "tool_calls": [{"id": "x", "function": call}]}
                self.reply(200, {"choices": [{"message": message}]})
            elif body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ["Paris ", "[1]."]:
                    event = {"choices": [{"delta": {"content": piece}}]}
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.write(b": keep-alive comment\n\ndata: [DONE]\n\n")
            else:
                self.reply(200, {"choices": [{"message": {"content": "Paris [1]."}}]})
        else:
            self.reply(404, {"error": "not found"})


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
    httpd.seen = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    httpd.url = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    yield httpd
    httpd.shutdown()


def test_list_embed_and_chat(server):
    llm.connect("openai", server.url)
    assert "chat-model" in llm.list_models()
    assert llm.missing_models("chat-model", "nope") == ["nope"]
    vectors = llm.embed(["cats", "dogs"], "text-embedding-nomic-embed-text-v1.5")
    assert vectors == fake_embed(["search_document: cats", "search_document: dogs"])
    assert "".join(llm.chat_stream("chat-model", [{"role": "user", "content": "hi"}])) == (
        "Paris [1]."
    )
    assert llm.chat_once("chat-model", [{"role": "user", "content": "hi"}], {"temperature": 0})
    path, body = server.seen[-1]
    assert body["temperature"] == 0 and "num_ctx" not in body


def test_tool_calls_round_trip(server):
    llm.connect("openai", server.url)
    from pocket_agent_ai.tools import ALL_TOOLS

    schemas = [ALL_TOOLS["read_file"].schema()]
    reply = llm.chat_with_tools("chat-model", [{"role": "user", "content": "hi"}], schemas)
    assert reply["tool_calls"] == [{"name": "read_file", "arguments": {"path": "france.md"}}]


def test_model_without_tools(server):
    llm.connect("openai", server.url)
    with pytest.raises(llm.ToolsNotSupported):
        llm.chat_with_tools("notools-model", [{"role": "user", "content": "hi"}], [{}])


def test_server_down():
    llm.connect("openai", "http://127.0.0.1:9/v1")  # nothing listens on port 9
    assert llm.missing_models("x") is None
    assert "Can't reach the model server" in llm.check_ollama("x")[0]
    assert not llm.can_pull()


def test_tool_messages_get_matching_ids():
    messages = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "read_file", "arguments": {"path": "a.md"}}},
                {"function": {"name": "search_files", "arguments": {"query": "x"}}},
            ],
        },
        {"role": "tool", "tool_name": "read_file", "content": "A"},
        {"role": "tool", "tool_name": "search_files", "content": "X"},
    ]
    converted = openai_compat.to_openai_messages(messages)
    calls = converted[1]["tool_calls"]
    assert [c["id"] for c in calls] == ["call_1", "call_2"]
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "a.md"}
    assert [m["tool_call_id"] for m in converted[2:]] == ["call_1", "call_2"]
    assert "tool_name" not in converted[2]


def test_local_and_remote_addresses():
    assert openai_compat.is_local("http://localhost:1234/v1")
    assert openai_compat.is_local("http://127.0.0.1:8080/v1")
    assert not openai_compat.is_local("https://api.example.com/v1")
    llm.connect("openai", "https://api.example.com/v1")
    assert llm.is_remote()


def test_unknown_provider_is_refused(config):
    with pytest.raises(ValueError):
        llm.connect("magic")
    config.provider = "magic"
    with pytest.raises(ValueError, match="provider"):
        config.validate()


def test_provider_is_part_of_the_index_fingerprint(config):
    from pocket_agent_ai.ingest import index_settings

    before = index_settings(config)
    config.provider = "openai"
    assert index_settings(config) != before


def test_full_flow_through_the_cli(server, docs):
    """new --provider openai, then ask: everything goes to the local server."""
    result = runner.invoke(
        app,
        ["new", str(docs), "--name", "lms", "--provider", "openai", "--base-url", server.url]
        + ["--model", "chat-model", "--yes"],
    )
    assert result.exit_code == 0, result.output
    config = cfg.load_config("lms")
    assert (config.provider, config.base_url) == ("openai", server.url)
    assert config.embed_model == "text-embedding-nomic-embed-text-v1.5"

    llm.connect("ollama", "")  # a new process would start with the default
    result = runner.invoke(app, ["ask", "lms", "What is the capital of France?"])
    assert result.exit_code == 0, result.output
    assert "Paris" in result.output and "france.md" in result.output
    assert any(path == "/v1/chat/completions" for path, _ in server.seen)


def test_missing_model_on_openai_server_is_not_downloaded(server, docs):
    result = runner.invoke(
        app,
        ["new", str(docs), "--provider", "openai", "--base-url", server.url]
        + ["--model", "not-loaded", "--yes"],
    )
    assert result.exit_code == 1
    assert "load 'not-loaded' in LM Studio" in result.output


def test_agent_tool_loop_over_openai(server, config):
    from pocket_agent_ai import ingest
    from pocket_agent_ai.agent import Agent

    config.provider, config.base_url = "openai", server.url
    config.model, config.embed_model = "chat-model", "text-embedding-nomic-embed-text-v1.5"
    config.tools = True
    ingest.ingest(config)
    tools_used = []
    answer = Agent(config).ask("capital of France?", on_tool=lambda d, ok: tools_used.append(ok))
    assert answer.text == "Paris [1]." and tools_used == [True]
    # The second request carried the tool result with the id of its call.
    _, body = [s for s in server.seen if s[0] == "/v1/chat/completions"][-1]
    tool_message = body["messages"][-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "call_1"


def test_using_is_per_thread_and_restores():
    import threading

    llm.connect("ollama", "")
    seen = {}

    def other_thread():
        seen["other"] = llm.current()

    with llm.using("openai", "http://localhost:1234/v1"):
        assert llm.current() == ("openai", "http://localhost:1234/v1")
        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join()
    assert seen["other"] == ("ollama", "")  # another thread keeps the default
    assert llm.current() == ("ollama", "")  # restored after the block
