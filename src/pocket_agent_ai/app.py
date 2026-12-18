"""`pocket-agent app`: the whole thing in one window, setup included.

The app is a small local web server (like `pocket-agent web`) with a page
that has two parts:

  1. Setup: checks this computer, helps install and start Ollama, downloads
     the right models, lets you pick a folder and creates the agent.
  2. Chat: all your agents in a sidebar, chat with sources, settings.

It uses the same protections as `web` (see web.py): 127.0.0.1 only, Host
check, a fresh token on every request, strict Content-Security-Policy, and
answers shown as text only.

Every API call is a POST with a JSON body. Slow work (downloads, indexing,
answers) replies with NDJSON: one JSON object per line, so the page can
show progress as it happens.
"""

from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path

from . import __version__, hardware, llm
from . import config as cfg
from .web import MAX_QUESTION_CHARS, LocalServer, SecureHandler, SecureState, deny_modify

# Settings the page may change, with a check for each value.
EDITABLE_SETTINGS = {
    "model": str,
    "template": str,
    "system_prompt": str,
    "tools": bool,
    "permission": str,
    "rerank": bool,
    "keyword_search": bool,
    "top_k": int,
    "max_distance": float,
    "temperature": float,
    "context_window": int,
}
# Ollama model names: letters, digits and . _ : / -  (e.g. "qwen2.5:7b")
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
STATIC_FILES = {
    "/": ("app.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}


def static_text(name: str) -> str:
    """A file from pocket_agent_ai/static (shipped inside the package)."""
    return resources.files("pocket_agent_ai").joinpath("static", name).read_text(encoding="utf-8")


@dataclass
class Running:
    """One agent that is loaded in the app."""

    agent: object
    lock: threading.Lock


class AppState(SecureState):
    """Everything the running app keeps: loaded agents and some locks."""

    def __init__(self, make_agent=None, picker=None):
        super().__init__()
        self.running: dict[str, Running] = {}
        self.agents_lock = threading.Lock()  # protects `running`
        self.pull_lock = threading.Lock()  # one model download at a time
        self.make_agent = make_agent or default_make_agent
        self.picker = picker  # tests replace the folder window

    def agent(self, config: cfg.AgentConfig) -> Running:
        """The loaded agent for this config (loaded on first use)."""
        with self.agents_lock:
            if config.name not in self.running:
                agent = self.make_agent(config)
                agent.guard.confirm_fn = deny_modify  # nobody can confirm in a browser
                self.running[config.name] = Running(agent, threading.Lock())
            return self.running[config.name]

    def forget(self, name: str) -> None:
        """Drop a loaded agent (after its settings changed or it was deleted)."""
        with self.agents_lock:
            self.running.pop(name, None)


def default_make_agent(config):
    from .agent import Agent  # loading ChromaDB takes a moment: only when needed

    return Agent(config)


# ---------------------------------------------------------------------------
# What the page gets to see
# ---------------------------------------------------------------------------


def agent_summary(name: str) -> dict:
    from .ingest import indexed_files

    try:
        config = cfg.load_config(name)
    except Exception as error:
        return {"name": name, "broken": str(error)}
    return {
        "name": name,
        "folder": config.folder,
        "model": config.model,
        "provider": config.provider,
        "permission": config.permission,
        "files": len(indexed_files(config)),
    }


def server_status(provider: str = "ollama", base_url: str = "") -> dict:
    """Is the model server running, and which models does it have?"""
    with llm.using(provider, base_url):
        try:
            models = llm.list_models()
        except Exception:
            return {
                "provider": provider,
                "running": False,
                "message": llm.down_message(),
                "installed": provider != "ollama" or hardware.find_ollama() is not None,
            }
        return {
            "provider": provider,
            "running": True,
            "installed": True,
            "label": llm.server_label(),
            "remote": llm.is_remote(),
            "chat_models": [m for m in models if not llm.is_embedding_model(m)],
            "embed_models": [m for m in models if llm.is_embedding_model(m)],
        }


def system_report() -> dict:
    specs = hardware.read_specs()
    return {
        "specs": specs.to_dict(),
        "recommendation": hardware.recommend(specs).to_dict(),
        "embed_model": asdict(hardware.EMBED_MODEL),
        "ollama": server_status("ollama", ""),
        "install": hardware.install_help(specs.system),
        "templates": {k: v for k, v in cfg.TEMPLATE_LABELS.items() if k != "custom"},
    }


def check_folder(folder: str) -> dict:
    from .ingest import iter_files
    from .wizard import check_folder as wizard_check
    from .wizard import suggest_name

    path, problem = wizard_check(folder or "")
    if path is None:
        return {"ok": False, "problem": problem}
    count = sum(1 for _ in iter_files(path, 20 * 1024 * 1024))
    return {
        "ok": True,
        "folder": str(path),
        "files": count,
        "suggested_name": suggest_name(path),
    }


def settings_of(config: cfg.AgentConfig) -> dict:
    data = asdict(config)
    data["templates"] = cfg.TEMPLATE_LABELS
    return data


def apply_settings(config: cfg.AgentConfig, changes: dict) -> cfg.AgentConfig:
    """Check and apply changes from the page. Raises ValueError if one is wrong."""
    for key, value in changes.items():
        kind = EDITABLE_SETTINGS.get(key)
        if kind is None:
            raise ValueError(f"'{key}' can't be changed here.")
        if kind is bool and not isinstance(value, bool):
            raise ValueError(f"'{key}' must be true or false.")
        if kind in (int, float) and (isinstance(value, bool) or not isinstance(value, int | float)):
            raise ValueError(f"'{key}' must be a number.")
        if kind is str and not isinstance(value, str):
            raise ValueError(f"'{key}' must be text.")
        setattr(config, key, kind(value))
    if "template" in changes and config.template in cfg.TEMPLATES:
        config.system_prompt = cfg.TEMPLATES[config.template]
    if config.top_k < 1 or config.top_k > 30:
        raise ValueError("top_k must be between 1 and 30.")
    if not 0 <= config.max_distance <= 2:
        raise ValueError("max_distance must be between 0 and 2.")
    if not 0 <= config.temperature <= 2:
        raise ValueError("temperature must be between 0 and 2.")
    if config.context_window < 1024:
        raise ValueError("context_window must be at least 1024.")
    config.validate()
    return config


# ---------------------------------------------------------------------------
# The request handler
# ---------------------------------------------------------------------------


def make_handler(state: AppState):
    state_ = state

    class Handler(SecureHandler):
        state = state_  # the token and allowed hosts the security checks use
        max_body = 64 * 1024  # custom instructions can be long

        def do_GET(self):
            if not self.host_ok():
                return
            static = STATIC_FILES.get(self.path)
            if static is None:
                self.send_json(404, {"error": "not found"})
                return
            name, content_type = static
            text = static_text(name)
            if name == "app.html":
                text = text.replace("{{TOKEN}}", state.token).replace("{{VERSION}}", __version__)
            self.send(200, text.encode(), content_type)

        def do_POST(self):
            if not self.host_ok():
                return
            data = self.read_json()
            if data is None:
                return
            try:
                self.route(self.path, data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except FileNotFoundError as error:
                self.send_json(404, {"error": str(error)})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except Exception as error:  # report it to the page instead of hanging
                self.send_json(500, {"error": str(error)})

        def route(self, path: str, data: dict) -> None:
            if path == "/api/state":
                names = cfg.list_agents()
                self.send_json(
                    200, {"version": __version__, "agents": [agent_summary(n) for n in names]}
                )
            elif path == "/api/system":
                self.send_json(200, system_report())
            elif path == "/api/server":
                self.send_json(
                    200,
                    server_status(
                        str(data.get("provider", "ollama")), str(data.get("base_url", ""))
                    ),
                )
            elif path == "/api/start-ollama":
                self.send_json(200, {"started": hardware.start_ollama()})
            elif path == "/api/pull":
                self.pull(str(data.get("model", "")))
            elif path == "/api/pick-folder":
                folder, problem = (state.picker or pick_folder_default)()
                self.send_json(200, {"folder": folder, "problem": problem})
            elif path == "/api/check-folder":
                self.send_json(200, check_folder(str(data.get("folder", ""))))
            elif path == "/api/agents/create":
                self.create_agent(data)
            elif path.startswith("/api/agents/"):
                parts = path.split("/")  # ["", "api", "agents", NAME, ACTION]
                if len(parts) != 5:
                    raise ValueError("bad address")
                self.agent_action(parts[3], parts[4], data)
            else:
                self.send_json(404, {"error": "not found"})

        # -- setup --------------------------------------------------------

        def pull(self, model: str) -> None:
            if not MODEL_NAME.match(model):
                raise ValueError("That isn't a valid model name.")
            emit = self.start_stream()
            with state.pull_lock, llm.using("ollama", ""):
                try:
                    llm.pull(
                        model,
                        on_progress=lambda status, done, total: emit(
                            {"type": "progress", "status": status, "done": done, "total": total}
                        ),
                    )
                    emit({"type": "done"})
                except (BrokenPipeError, ConnectionResetError):
                    raise
                except Exception as error:
                    emit({"type": "error", "text": f"Download failed: {error}"})

        def create_agent(self, data: dict) -> None:
            from .wizard import name_problem

            name = str(data.get("name", "")).strip()
            if problem := name_problem(name):
                raise ValueError(problem)
            if cfg.agent_dir(name).exists():
                raise ValueError(f"An agent called {name!r} already exists. Choose another name.")
            checked = check_folder(str(data.get("folder", "")))
            if not checked["ok"]:
                raise ValueError(checked["problem"])
            template = str(data.get("template", "qa"))
            instructions = str(data.get("instructions", "")).strip()
            if instructions:
                template, prompt = "custom", instructions
            elif template in cfg.TEMPLATES:
                prompt = cfg.TEMPLATES[template]
            else:
                raise ValueError(f"Unknown template {template!r}.")
            provider = str(data.get("provider", "ollama"))
            config = cfg.AgentConfig(
                name=name,
                folder=checked["folder"],
                model=str(data.get("model", "")).strip(),
                embed_model=str(data.get("embed_model") or hardware.EMBED_MODEL.name),
                template=template,
                system_prompt=prompt,
                tools=bool(data.get("tools", False)),
                provider=provider,
                base_url=str(data.get("base_url", "")) if provider != "ollama" else "",
            )
            if not config.model:
                raise ValueError("Choose a chat model first.")
            cfg.save_config(config)
            self.index(config)

        def index(self, config: cfg.AgentConfig) -> None:
            """Index the folder, streaming progress, then report the result."""
            from .ingest import ingest

            emit = self.start_stream()
            running = state.agent(config) if config.name in state.running else None
            lock = running.lock if running else threading.Lock()
            with lock, llm.using(config.provider, config.base_url):
                try:
                    result = ingest(
                        config,
                        on_progress=lambda file, done, total: emit(
                            {"type": "progress", "file": file, "done": done, "total": total}
                        ),
                    )
                except (BrokenPipeError, ConnectionResetError):
                    raise
                except Exception as error:
                    emit({"type": "error", "text": str(error)})
                    return
                if running:
                    running.agent.refresh()
                emit(
                    {
                        "type": "done",
                        "summary": result.summary(),
                        "failed": result.failed,
                        "empty": result.empty,
                    }
                )

        # -- one agent ------------------------------------------------------

        def agent_action(self, name: str, action: str, data: dict) -> None:
            if not cfg.is_valid_name(name):
                raise ValueError("bad agent name")
            config = cfg.load_config(name)  # FileNotFoundError -> 404

            if action == "ask":
                question = str(data.get("question", "")).strip()
                if not question or len(question) > MAX_QUESTION_CHARS:
                    raise ValueError("empty or too long question")
                running = state.agent(config)

                def passages(answer):
                    return {
                        "passages": [
                            {"label": c.label, "text": c.text[:1200]} for c in answer.chunks
                        ]
                    }

                with llm.using(config.provider, config.base_url):
                    self.stream_answer(running.agent, question, running.lock, extra=passages)
            elif action == "reset":
                running = state.agent(config)
                with running.lock:
                    running.agent.reset()
                self.send_json(200, {"ok": True})
            elif action == "settings":
                changes = data.get("changes")
                if changes:
                    if not isinstance(changes, dict):
                        raise ValueError("changes must be an object")
                    config = apply_settings(config, changes)
                    cfg.save_config(config)
                    state.forget(name)  # reload with the new settings
                self.send_json(200, settings_of(config))
            elif action == "update":
                self.index(config)
            elif action == "delete":
                if data.get("confirm") != name:
                    raise ValueError("Type the agent's name to confirm.")
                state.forget(name)
                cfg.delete_agent(name)
                self.send_json(200, {"ok": True})
            else:
                self.send_json(404, {"error": "not found"})

    return Handler


def pick_folder_default():
    from .folder_picker import pick_folder

    return pick_folder()


def create_app_server(port: int = 8766, make_agent=None, picker=None):
    """Make (but don't start) the app server. port=0 picks a free port."""
    state = AppState(make_agent=make_agent, picker=picker)
    server = LocalServer(("127.0.0.1", port), make_handler(state))
    state.set_port(server.server_address[1])
    return server, state


def app_url(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/"


def static_dir() -> Path:
    return Path(str(resources.files("pocket_agent_ai").joinpath("static")))
