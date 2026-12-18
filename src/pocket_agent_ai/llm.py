"""Every call to a model goes through this file.

Two kinds of model servers are supported ("providers"):

  ollama   the default. Uses the `ollama` package. Its address can be
           changed with OLLAMA_HOST (default http://localhost:11434).
  openai   any server with an OpenAI-style API, like LM Studio or the
           llama.cpp server (see openai_compat.py). Set `provider: openai`
           and `base_url` in agent.yaml.

Which one is used is set once with connect() (the CLI does this after
loading an agent). Keeping every model call in one small file makes the
rest of the code easier to read, and lets the tests swap these functions
for fakes (so the tests run without any model server).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import ollama

from . import openai_compat

PROVIDERS = ("ollama", "openai")

# The server in use. Defaults can come from environment variables, so
# `pocket-agent new` and `doctor` can be pointed at LM Studio too.
_default = [
    os.environ.get("POCKET_AGENT_PROVIDER", "ollama"),
    os.environ.get("POCKET_AGENT_BASE_URL", ""),
]
# The app serves several agents at once, each maybe on another server, so a
# request can choose its own server for its own thread with `using()`.
_local = threading.local()


def _check(provider: str) -> None:
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown provider {provider!r}: choose one of {PROVIDERS}.")


def connect(provider: str = "ollama", base_url: str = "") -> None:
    """Choose the model server for the following calls (the whole program)."""
    _check(provider)
    _default[:] = [provider, base_url]


def use_config(config) -> None:
    """Connect to the server an agent's settings name."""
    connect(config.provider, config.base_url)


@contextmanager
def using(provider: str = "ollama", base_url: str = ""):
    """Use this server for calls made inside the `with` block, in this thread only."""
    _check(provider)
    previous = getattr(_local, "server", None)
    _local.server = (provider, base_url)
    try:
        yield
    finally:
        _local.server = previous


def current() -> tuple[str, str]:
    """(provider, base_url) in use right now."""
    return getattr(_local, "server", None) or (_default[0], _default[1])


def _openai() -> bool:
    return current()[0] == "openai"


def _url() -> str:
    return current()[1] or openai_compat.DEFAULT_BASE_URL


def can_pull() -> bool:
    """Only Ollama can download models for us."""
    return not _openai()


def server_label() -> str:
    """A short name for the server, for messages."""
    if _openai():
        return f"model server at {_url()}"
    return f"Ollama at {os.environ.get('OLLAMA_HOST', 'http://localhost:11434')}"


def is_remote() -> bool:
    """True if documents would be sent to another computer."""
    if _openai():
        return not openai_compat.is_local(_url())
    return not openai_compat.is_local(os.environ.get("OLLAMA_HOST", "http://localhost:11434"))


def down_message() -> str:
    if _openai():
        return (
            f"Can't reach the model server at {_url()}. Is it running?\n"
            "  Fix: start the server in LM Studio (Developer tab) or run llama-server, "
            "and check base_url in agent.yaml."
        )
    return OLLAMA_DOWN


def missing_fix(model: str) -> str:
    """How to get a missing model."""
    if _openai():
        return f"load '{model}' in LM Studio (or start llama-server with it)"
    return f"ollama pull {model}"


def normalize(model: str) -> str:
    """'llama3.2' and 'llama3.2:latest' are the same model in Ollama."""
    if _openai():
        return model  # other servers use the names exactly as listed
    return model if ":" in model else f"{model}:latest"


def list_models() -> list[str]:
    """Names of the models already pulled into Ollama.

    Raises ConnectionError if the server is not running.
    """
    if _openai():
        return openai_compat.list_models(_url())
    response = ollama.list()
    return sorted(m.model for m in response.models if m.model)


def is_embedding_model(name: str) -> bool:
    """A simple guess based on the name (e.g. nomic-embed-text, mxbai-embed-large)."""
    return "embed" in name.lower()


OLLAMA_DOWN = (
    "Can't reach Ollama. Is it running?\n"
    "  Fix: install it from https://ollama.com and start it "
    "(open the Ollama app, or run `ollama serve`)."
)


def missing_models(*models: str) -> list[str] | None:
    """Which of `models` are not pulled yet. None if Ollama can't be reached."""
    try:
        installed = {normalize(m) for m in list_models()}
    except Exception:  # connection refused, timeout, ...
        return None
    return [m for m in models if normalize(m) not in installed]


def check_ollama(*models: str) -> list[str]:
    """Check Ollama is running and the given models are pulled.

    Returns a list of problems, each with a suggested fix.
    An empty list means everything is fine.
    """
    missing = missing_models(*models)
    if missing is None:
        return [down_message()]
    return [f"Model '{m}' is not available.\n  Fix: {missing_fix(m)}" for m in missing]


# Some embedding models search much better when told whether a text is a
# document being stored or a question being asked. (See each model's page
# on ollama.com.) Models not listed here get no prefix.
EMBED_PREFIXES: dict[str, tuple[str, str]] = {
    # model name start: (prefix for documents, prefix for questions)
    "nomic-embed-text": ("search_document: ", "search_query: "),
    "mxbai-embed-large": ("", "Represent this sentence for searching relevant passages: "),
}


def embed_prefix(model: str, kind: str) -> str:
    for name, (doc_prefix, query_prefix) in EMBED_PREFIXES.items():
        # "in", not "startswith": LM Studio calls it text-embedding-nomic-embed-text-v1.5
        if name in model:
            return query_prefix if kind == "query" else doc_prefix
    return ""


def embed(texts: list[str], model: str, kind: str = "document") -> list[list[float]]:
    """Turn texts into embedding vectors (one vector per text).

    kind is "document" (text being stored) or "query" (a user question).
    """
    if not texts:
        return []
    prefix = embed_prefix(model, kind)
    if _openai():
        return openai_compat.embed(_url(), model, [prefix + t for t in texts])
    response = ollama.embed(model=model, input=[prefix + t for t in texts])
    return [list(v) for v in response.embeddings]


def chat_stream(model: str, messages: list[dict], options: dict | None = None) -> Iterator[str]:
    """Ask the model and yield the answer piece by piece as it is generated.

    options: e.g. {"num_ctx": 8192, "temperature": 0.2}. num_ctx matters:
    without it Ollama may silently cut off the start of a long prompt
    (which is where the documents are!).
    """
    if _openai():
        yield from openai_compat.chat_stream(_url(), model, messages, options)
        return
    for part in ollama.chat(model=model, messages=messages, stream=True, options=options):
        text = part.message.content
        if text:
            yield text


def chat_once(model: str, messages: list[dict], options: dict | None = None) -> str:
    """One non-streaming chat call; returns the whole reply text."""
    if _openai():
        return openai_compat.chat_once(_url(), model, messages, options)
    response = ollama.chat(model=model, messages=messages, options=options)
    return response.message.content or ""


def chat_with_tools(
    model: str, messages: list[dict], tools: list[dict], options: dict | None = None
) -> dict:
    """One (non-streaming) chat call that may return tool calls.

    Returns {"content": str, "tool_calls": [{"name": str, "arguments": dict}, ...]}

    Raises ToolsNotSupported if the model can't use tools.
    """
    if _openai():
        try:
            return openai_compat.chat_with_tools(_url(), model, messages, tools, options)
        except openai_compat.ServerError as error:
            # LM Studio / llama.cpp answer 400 or 500 with a message about tools.
            if error.status in (400, 422, 500, 501) and "tool" in error.body.lower():
                raise ToolsNotSupported(str(error)) from error
            raise
    try:
        response = ollama.chat(model=model, messages=messages, tools=tools, options=options)
    except ollama.ResponseError as error:
        if "tool" in str(error).lower():
            raise ToolsNotSupported(str(error)) from error
        raise
    message = response.message
    calls = [
        {"name": call.function.name, "arguments": dict(call.function.arguments or {})}
        for call in (message.tool_calls or [])
    ]
    return {"content": message.content or "", "tool_calls": calls}


def pull(model: str, on_progress=None) -> None:
    """Download a model into Ollama.

    on_progress(status, completed_bytes, total_bytes) is called as it goes.
    """
    if _openai():
        raise RuntimeError(f"Can't download models from this server: {missing_fix(model)}.")
    for update in ollama.pull(model, stream=True):
        if on_progress:
            on_progress(update.status or "", update.completed or 0, update.total or 0)


# Models we suggest when nothing is installed yet (name, size, description).
RECOMMENDED_CHAT_MODELS = [
    ("llama3.2", "2.0 GB", "small and fast, fine on 8 GB RAM, supports tools"),
    ("qwen2.5:7b", "4.7 GB", "better answers, needs about 16 GB RAM, supports tools"),
    ("qwen2.5:3b", "1.9 GB", "small, good with many languages"),
]
RECOMMENDED_EMBED_MODEL = ("nomic-embed-text", "274 MB")


class ToolsNotSupported(Exception):
    """The chosen model does not support tool calling."""
