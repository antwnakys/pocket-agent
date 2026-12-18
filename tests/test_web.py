"""Tests for the browser UI (web.py): it works, and other websites can't use it."""

import http.client
import json
import re
import threading

import pytest

from pocket_agent_ai import ingest
from pocket_agent_ai.agent import Agent
from pocket_agent_ai.web import create_server

from .conftest import fake_embed


@pytest.fixture
def web(config):
    ingest.ingest(config, embed_fn=fake_embed)
    agent = Agent(config, embed_fn=fake_embed, chat_fn=lambda messages: iter(["Paris ", "[1]."]))
    server, app = create_server(agent, "test-agent", port=0)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield server, app, agent
    server.shutdown()
    server.server_close()


def request(server, method, path, body=None, headers=None, host=None):
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    all_headers = {"Host": host or f"127.0.0.1:{port}"}
    all_headers.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        all_headers["Content-Type"] = "application/json"
    connection.request(method, path, body=data, headers=all_headers)
    response = connection.getresponse()
    return response.status, response.read().decode(), dict(response.getheaders())


def test_page_has_token_and_strict_security_headers(web):
    server, app, _ = web
    status, page, headers = request(server, "GET", "/")
    assert status == 200 and app.token in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    assert request(server, "GET", "/app.js")[0] == 200
    assert request(server, "GET", "/app.css")[0] == 200
    assert request(server, "GET", "/nope")[0] == 404


def test_server_only_listens_on_this_computer(web):
    server, _, _ = web
    assert server.server_address[0] == "127.0.0.1"


def test_ask_streams_tokens_then_sources(web):
    server, app, _ = web
    status, body, headers = request(
        server, "POST", "/api/ask", {"question": "capital of France?"}, {"X-Token": app.token}
    )
    assert status == 200 and headers["Content-Type"] == "application/x-ndjson"
    events = [json.loads(line) for line in body.splitlines()]
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Paris [1]."
    assert events[-1] == {"type": "done", "sources": ["france.md"], "found": True}


def test_requests_without_the_token_are_refused(web):
    server, app, agent = web
    asked = []
    agent.ask = lambda *a, **k: asked.append(1)
    for headers in ({}, {"X-Token": "guess"}):
        status, _, _ = request(server, "POST", "/api/ask", {"question": "hi"}, headers)
        assert status == 403
    assert asked == []


@pytest.mark.parametrize("host", ["evil.example:8765", "attacker.com", ""])
def test_wrong_host_header_is_refused(web, host):
    """A DNS-rebinding page would send its own domain as Host."""
    server, app, _ = web
    status, _, _ = request(server, "GET", "/", host=host or "x")
    assert status == 403
    status, _, _ = request(
        server, "POST", "/api/ask", {"question": "hi"}, {"X-Token": app.token}, host=host or "x"
    )
    assert status == 403


def test_localhost_name_is_accepted(web):
    server, _, _ = web
    assert request(server, "GET", "/", host=f"localhost:{server.server_address[1]}")[0] == 200


def test_bad_questions(web):
    server, app, _ = web
    token = {"X-Token": app.token}
    assert request(server, "POST", "/api/ask", {"question": "  "}, token)[0] == 400
    assert request(server, "POST", "/api/ask", {"question": "x" * 4001}, token)[0] == 400
    assert request(server, "POST", "/api/ask", ["not", "an", "object"], token)[0] == 400


def test_reset_clears_the_conversation(web):
    server, app, agent = web
    agent.history = [{"role": "user", "content": "old"}]
    assert request(server, "POST", "/api/reset", {}, {"X-Token": app.token})[0] == 200
    assert agent.history == []


def test_modify_actions_are_always_refused_in_the_browser(web):
    _, _, agent = web
    assert agent.guard.confirm_fn("append_to_file: add x to notes.md") is False


def test_errors_are_reported_in_the_stream(web):
    server, app, agent = web

    def broken(*args, **kwargs):
        raise ConnectionError("model server stopped")

    agent.ask = broken
    _, body, _ = request(server, "POST", "/api/ask", {"question": "hi"}, {"X-Token": app.token})
    assert json.loads(body.splitlines()[-1]) == {"type": "error", "text": "model server stopped"}


def test_agent_name_is_escaped_in_the_page(config):
    from pocket_agent_ai.web import PAGE, escape_html

    assert "<script>" not in escape_html("<script>")
    assert re.search(r"\{\{NAME\}\}", PAGE)  # the name is filled in by the server
