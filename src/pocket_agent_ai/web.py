"""`pocket-agent web NAME`: chat with an agent in your browser.

A tiny web server from Python's standard library. It only listens on
127.0.0.1, so other computers can't reach it. Because websites you visit
can still try to send requests to 127.0.0.1, it also:

  - checks the Host header (blocks "DNS rebinding" tricks),
  - requires a secret token, made fresh at every start, on every request
    that does something (other sites can't read the page, so they can't
    know it),
  - tells the browser to load nothing from other sites (Content-Security-Policy),
  - shows answers as plain text, never as HTML (the model's text could
    contain anything a document said).

Actions that need 'modify' permission are always refused here: confirming
them is only possible in the terminal chat.

Answers are streamed as "NDJSON": one small JSON object per line, e.g.
    {"type": "token", "text": "Par"}
    {"type": "done", "sources": ["france.md"], "found": true}
"""

from __future__ import annotations

import json
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_QUESTION_CHARS = 4000

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def deny_modify(question: str) -> bool:
    """The Guard's confirmation in the web UI: always no."""
    return False


class SecureState:
    """What every local web server needs: a fresh token and the allowed hosts."""

    def __init__(self):
        self.token = secrets.token_urlsafe(24)
        self.allowed_hosts: set[str] = set()

    def set_port(self, port: int) -> None:
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}


class SecureHandler(BaseHTTPRequestHandler):
    """Request handling shared by `web` and `app`: the security checks and helpers.

    Subclasses set `state` (a SecureState) and write do_GET / do_POST.
    """

    state: SecureState
    max_body = MAX_QUESTION_CHARS * 4 + 1000
    server_version = "pocket-agent"
    sys_version = ""

    def log_message(self, *args):  # no request log in the terminal
        pass

    def send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status: int, data: dict) -> None:
        self.send(status, json.dumps(data).encode(), "application/json")

    def host_ok(self) -> bool:
        """Refuse requests for any other host name (DNS rebinding)."""
        if self.headers.get("Host", "") not in self.state.allowed_hosts:
            self.send_json(403, {"error": "wrong host"})
            return False
        return True

    def read_json(self) -> dict | None:
        """The request body, if the request carries the right token."""
        if not secrets.compare_digest(self.headers.get("X-Token", ""), self.state.token):
            self.send_json(403, {"error": "missing or wrong token (reload the page)"})
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > self.max_body:
                raise ValueError("too long")
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("expected an object")
            return data
        except ValueError:
            self.send_json(400, {"error": "bad request"})
            return None

    def start_stream(self):
        """Start an NDJSON reply. Returns emit(event), which sends one line."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()

        def emit(event: dict) -> None:
            self.wfile.write((json.dumps(event) + "\n").encode())
            self.wfile.flush()

        return emit

    def stream_answer(self, agent, question: str, lock, extra=None) -> None:
        """Ask the agent and stream tokens, tool calls and the sources."""
        emit = self.start_stream()
        with lock:
            try:
                answer = agent.ask(
                    question,
                    on_token=lambda text: emit({"type": "token", "text": text}),
                    on_tool=lambda text, ok: emit({"type": "tool", "text": text, "ok": ok}),
                )
                done = {"type": "done", "sources": answer.sources, "found": answer.found}
                if extra:
                    done.update(extra(answer))
                emit(done)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser tab was closed
            except Exception as error:  # e.g. the model server stopped
                try:
                    emit({"type": "error", "text": str(error)})
                except OSError:
                    pass


class WebApp(SecureState):
    """The state of one running web UI: the agent, the token, a lock."""

    def __init__(self, agent, name: str):
        super().__init__()
        self.agent = agent
        self.name = name
        self.lock = threading.Lock()  # one question at a time (one conversation)
        agent.guard.confirm_fn = deny_modify


def make_handler(app: WebApp):
    class Handler(SecureHandler):
        state = app

        def do_GET(self):
            if not self.host_ok():
                return
            if self.path == "/":
                page = PAGE.replace("{{TOKEN}}", app.token).replace(
                    "{{NAME}}", escape_html(app.name)
                )
                self.send(200, page.encode(), "text/html; charset=utf-8")
            elif self.path == "/app.js":
                self.send(200, SCRIPT.encode(), "text/javascript; charset=utf-8")
            elif self.path == "/app.css":
                self.send(200, STYLE.encode(), "text/css; charset=utf-8")
            else:
                self.send_json(404, {"error": "not found"})

        def do_POST(self):
            if not self.host_ok():
                return
            data = self.read_json()
            if data is None:
                return
            if self.path == "/api/reset":
                with app.lock:
                    app.agent.reset()
                self.send_json(200, {"ok": True})
            elif self.path == "/api/ask":
                question = str(data.get("question", "")).strip()
                if not question or len(question) > MAX_QUESTION_CHARS:
                    self.send_json(400, {"error": "empty or too long question"})
                    return
                self.stream_answer(app.agent, question, app.lock)
            else:
                self.send_json(404, {"error": "not found"})

    return Handler


def escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


class LocalServer(ThreadingHTTPServer):
    """The HTTP server used by `web` and `app`, on 127.0.0.1 only.

    Python's server normally sets SO_REUSEADDR. On Windows that lets a
    second program open the same port as a running one, so both would
    "work" and requests would go to either. There we turn it off, so a
    taken port gives an error, as on other systems.
    """

    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True  # don't wait for open connections when stopping


def create_server(agent, name: str, port: int = 8765) -> tuple[LocalServer, WebApp]:
    """Make (but don't start) the server. port=0 picks a free port."""
    app = WebApp(agent, name)
    server = LocalServer(("127.0.0.1", port), make_handler(app))
    app.set_port(server.server_address[1])
    return server, app


# ---------------------------------------------------------------------------
# The page. Kept in this file so the package needs no extra data files.
# ---------------------------------------------------------------------------

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="token" content="{{TOKEN}}">
<title>{{NAME}} · pocket-agent</title>
<link rel="stylesheet" href="/app.css">
<script src="/app.js" defer></script>
</head>
<body>
<header>
  <h1>{{NAME}}</h1>
  <button id="reset" type="button" title="Forget the conversation">New topic</button>
</header>
<main id="log" aria-live="polite"></main>
<form id="ask">
  <textarea id="question" rows="2" placeholder="Ask about your files…" required></textarea>
  <button id="send" type="submit">Ask</button>
</form>
<footer>Runs on this computer. Answers can be wrong: check the sources.</footer>
</body>
</html>
"""

SCRIPT = r"""
"use strict";
const token = document.querySelector('meta[name="token"]').content;
const log = document.getElementById("log");
const form = document.getElementById("ask");
const input = document.getElementById("question");
const send = document.getElementById("send");

function add(kind, text) {
  const div = document.createElement("div");
  div.className = "msg " + kind;
  div.textContent = text;          // always text, never HTML
  log.appendChild(div);
  div.scrollIntoView({block: "end"});
  return div;
}

// A very small markdown renderer: paragraphs, lists, headings, **bold**, `code`.
// It builds elements one by one and only ever sets textContent, so text from
// the model can never become HTML or a script.
function inline(parent, text) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/);
  for (const part of parts) {
    if (/^\*\*[^*]+\*\*$/.test(part)) {
      parent.appendChild(Object.assign(document.createElement("strong"),
                                       {textContent: part.slice(2, -2)}));
    } else if (/^`[^`]+`$/.test(part)) {
      parent.appendChild(Object.assign(document.createElement("code"),
                                       {textContent: part.slice(1, -1)}));
    } else if (part) {
      parent.appendChild(document.createTextNode(part));
    }
  }
}

function render(target, markdown) {
  target.textContent = "";
  let list = null;
  for (const block of markdown.split(/\n{2,}/)) {
    for (const line of block.split("\n")) {
      const item = line.match(/^\s*(?:[-*]|(\d+)\.)\s+(.*)$/);
      if (item) {
        const tag = item[1] ? "ol" : "ul";
        if (!list || list.tagName.toLowerCase() !== tag) {
          list = target.appendChild(document.createElement(tag));
        }
        inline(list.appendChild(document.createElement("li")), item[2]);
        continue;
      }
      list = null;
      if (!line.trim()) continue;
      const heading = line.match(/^#{1,6}\s+(.*)$/);
      const element = document.createElement(heading ? "h3" : "p");
      inline(element, heading ? heading[1] : line);
      target.appendChild(element);
    }
    list = null;
  }
}

async function post(path, body) {
  return fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": token},
    body: JSON.stringify(body || {}),
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = input.value.trim();
  if (!question) return;
  add("user", question);
  input.value = "";
  send.disabled = true;
  const answer = add("bot thinking", "Searching your files…");
  let text = "";
  try {
    const response = await post("/api/ask", {question});
    if (!response.ok) throw new Error((await response.json()).error);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      let newline;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const event = JSON.parse(buffer.slice(0, newline));
        buffer = buffer.slice(newline + 1);
        if (event.type === "token") {
          text += event.text;
          answer.classList.remove("thinking");
          render(answer, text);
        } else if (event.type === "tool") {
          log.insertBefore(
            Object.assign(document.createElement("div"), {
              className: "msg tool",
              textContent: "tool: " + event.text + (event.ok ? " ✓" : " ✗ denied"),
            }),
            answer);
        } else if (event.type === "done" && event.sources.length) {
          const list = document.createElement("ol");
          list.className = "sources";
          for (const source of event.sources) {
            const item = document.createElement("li");
            item.textContent = source;
            list.appendChild(item);
          }
          answer.appendChild(list);
        } else if (event.type === "error") {
          answer.classList.add("error");
          answer.textContent = "Error: " + event.text;
        }
      }
    }
  } catch (error) {
    answer.classList.add("error");
    answer.textContent = "Error: " + error.message;
  } finally {
    send.disabled = false;
    input.focus();
  }
});

input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});

document.getElementById("reset").addEventListener("click", async () => {
  await post("/api/reset");
  log.textContent = "";
});
"""

STYLE = """
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 52rem; min-height: 100vh; display: flex; flex-direction: column;
       font: 16px/1.5 system-ui, sans-serif; color: #1d1d1f; background: #f7f7f8; }
header { display: flex; align-items: center; justify-content: space-between; padding: 1rem; }
h1 { font-size: 1.2rem; margin: 0; }
main { flex: 1; padding: 0 1rem; }
.msg { margin: .6rem 0; padding: .7rem .9rem; border-radius: .6rem; white-space: pre-wrap;
       overflow-wrap: anywhere; }
.user { background: #dbeafe; margin-left: 15%; }
.bot { background: #fff; border: 1px solid #e5e5ea; margin-right: 5%; white-space: normal; }
.bot p, .bot ul, .bot ol, .bot h3 { margin: .3rem 0; }
.bot h3 { font-size: 1rem; }
code { font: .9em ui-monospace, monospace; background: rgba(127,127,127,.15); padding: 0 .25em;
       border-radius: .25em; }
.thinking { color: #6e6e73; font-style: italic; }
.tool { color: #6e6e73; font-size: .85rem; padding: .1rem .9rem; }
.error { color: #b91c1c; }
.sources { margin: .6rem 0 0; padding-left: 1.4rem; color: #6e6e73; font-size: .85rem;
           white-space: normal; }
form { display: flex; gap: .5rem; padding: 1rem; position: sticky; bottom: 0; background: #f7f7f8; }
textarea { flex: 1; font: inherit; padding: .6rem; border: 1px solid #c7c7cc; border-radius: .5rem;
           resize: vertical; }
button { font: inherit; padding: .5rem 1rem; border: 0; border-radius: .5rem; background: #2563eb;
         color: #fff; cursor: pointer; }
button:disabled { opacity: .5; cursor: wait; }
#reset { background: #e5e5ea; color: #1d1d1f; }
footer { padding: 0 1rem 1rem; color: #6e6e73; font-size: .8rem; }
@media (prefers-color-scheme: dark) {
  body, form { background: #1c1c1e; color: #f2f2f7; }
  .bot { background: #2c2c2e; border-color: #3a3a3c; }
  .user { background: #1e3a5f; }
  textarea { background: #2c2c2e; color: #f2f2f7; border-color: #3a3a3c; }
  #reset { background: #3a3a3c; color: #f2f2f7; }
}
"""
