"""Talk to "OpenAI-compatible" local servers: LM Studio, llama.cpp, vLLM, ...

Many local model programs offer the same web API as OpenAI (/v1/models,
/v1/embeddings, /v1/chat/completions). This file speaks that API using only
Python's standard library (urllib + json), so no extra package is needed.

Typical addresses (the `base_url` in agent.yaml):
    LM Studio          http://localhost:1234/v1   (start the server in the Developer tab)
    llama.cpp server   http://localhost:8080/v1   (llama-server -m model.gguf --embeddings)

llm.py calls these functions when an agent has `provider: openai`.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Iterator
from urllib.parse import urlparse

DEFAULT_BASE_URL = "http://localhost:1234/v1"  # LM Studio's default
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


class ServerError(Exception):
    """The server answered with an error (the message includes its reply)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def is_local(base_url: str) -> bool:
    """True if the address points at this computer (documents stay here)."""
    return (urlparse(base_url).hostname or "") in LOCAL_HOSTS


def _open(base_url: str, path: str, payload: dict | None = None, timeout: float = 600):
    """Send one request and return the open response (caller closes it)."""
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    request.add_header("Content-Type", "application/json")
    # Local servers ignore the key; some setups require one.
    key = os.environ.get("OPENAI_API_KEY")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    # Never send requests for this computer through a proxy.
    handlers = [urllib.request.ProxyHandler({})] if is_local(base_url) else []
    opener = urllib.request.build_opener(*handlers)
    try:
        return opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise ServerError(error.code, body) from None
    except urllib.error.URLError as error:
        raise ConnectionError(f"Can't reach {base_url}: {error.reason}") from None


def _request_json(base_url: str, path: str, payload: dict | None = None, timeout=600) -> dict:
    with _open(base_url, path, payload, timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def list_models(base_url: str) -> list[str]:
    data = _request_json(base_url, "/models", timeout=10)
    return sorted(item["id"] for item in data.get("data", []) if item.get("id"))


def embed(base_url: str, model: str, texts: list[str]) -> list[list[float]]:
    data = _request_json(base_url, "/embeddings", {"model": model, "input": texts})
    # Results carry an "index"; sort by it in case they arrive out of order.
    items = sorted(data["data"], key=lambda item: item.get("index", 0))
    return [list(item["embedding"]) for item in items]


def _body(model: str, messages: list[dict], options: dict | None, **extra) -> dict:
    body = {"model": model, "messages": to_openai_messages(messages), **extra}
    if options and "temperature" in options:
        body["temperature"] = options["temperature"]
    # (num_ctx is Ollama-only: in LM Studio/llama.cpp the context size is set in the app.)
    return body


def chat_stream(
    base_url: str, model: str, messages: list[dict], options: dict | None = None
) -> Iterator[str]:
    """Yield the answer piece by piece (the server sends "data: {...}" lines)."""
    with _open(base_url, "/chat/completions", _body(model, messages, options, stream=True)) as r:
        for raw in r:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue  # blank lines and comments between events
            data = line[len("data:") :].strip()
            if data == "[DONE]":
                break
            choices = json.loads(data).get("choices") or [{}]
            text = (choices[0].get("delta") or {}).get("content")
            if text:
                yield text


def chat_once(base_url: str, model: str, messages: list[dict], options: dict | None = None) -> str:
    data = _request_json(base_url, "/chat/completions", _body(model, messages, options))
    return data["choices"][0]["message"].get("content") or ""


def chat_with_tools(
    base_url: str, model: str, messages: list[dict], tools: list[dict], options=None
) -> dict:
    """Same result shape as llm.chat_with_tools: {"content", "tool_calls"}.

    A server that can't use tools answers with an error (ServerError);
    llm.py turns that into ToolsNotSupported.
    """
    body = _body(model, messages, options, tools=tools)
    message = _request_json(base_url, "/chat/completions", body)["choices"][0]["message"]
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):  # OpenAI sends the arguments as a JSON string
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = {}
        calls.append({"name": function.get("name", ""), "arguments": dict(arguments)})
    return {"content": message.get("content") or "", "tool_calls": calls}


def to_openai_messages(messages: list[dict]) -> list[dict]:
    """Convert our (Ollama-style) messages to the OpenAI format.

    The differences are only in tool calls: OpenAI wants an id on each call,
    the arguments as a JSON string, and each tool result to name the id of
    the call it answers.
    """
    converted = []
    pending_ids: list[str] = []  # ids of calls that still wait for their result
    counter = 0
    for message in messages:
        if message.get("role") == "assistant" and message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                function = call.get("function", call)
                counter += 1
                call_id = f"call_{counter}"
                pending_ids.append(call_id)
                calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": function["name"],
                            "arguments": json.dumps(function.get("arguments") or {}),
                        },
                    }
                )
            converted.append(
                {"role": "assistant", "content": message.get("content") or "", "tool_calls": calls}
            )
        elif message.get("role") == "tool":
            call_id = pending_ids.pop(0) if pending_ids else f"call_{counter}"
            converted.append(
                {"role": "tool", "tool_call_id": call_id, "content": message.get("content", "")}
            )
        else:
            converted.append({"role": message["role"], "content": message.get("content", "")})
    return converted
