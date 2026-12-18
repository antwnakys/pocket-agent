# Technical decisions

## Local-only stack: Ollama + ChromaDB

**Decision:** all inference goes through a local Ollama server, and vectors live in an embedded ChromaDB `PersistentClient` per agent.

**Why:** the project's premise is that documents never leave the machine. Ollama provides chat, embeddings, tool calling and model downloads behind one HTTP API. Embedded ChromaDB needs no separate service. Chroma telemetry is turned off explicitly (`anonymized_telemetry=False`).

**Trade-off:** Ollama is the only server with built-in model downloads. Other runtimes are supported through their OpenAI-compatible API (next section), but the models must be loaded there by hand.

## One gateway module, two providers

**Decision:** `llm.py` is the only module that calls a model server. An agent's `provider` (`ollama` or `openai`) and `base_url` select the backend with `llm.connect()`. The OpenAI-compatible client (`openai_compat.py`) uses `urllib` instead of the `openai` package. `Agent` and `ingest()` accept `embed_fn`, `chat_fn`, `tool_chat_fn` and `rerank_fn` parameters that default to the real calls.

**Why:**
- Keeping model access in one place makes the full pipeline, CLI included, testable with deterministic fakes and no server.
- LM Studio, llama.cpp, vLLM and others share one API. Four endpoints and server-sent events fit in about 200 lines of standard library, so a new dependency wasn't justified.
- The selection is module state set once per process, so `wizard.py`, `doctor.py` and `ui.py` didn't need a provider parameter threaded through every call.

**Trade-offs:**
- `num_ctx` has no OpenAI equivalent, so the context size must be set in the server.
- Tool messages are converted (ids, JSON-string arguments, `tool_call_id`), which relies on tool results arriving in call order. The agent loop guarantees that order.
- The provider is part of the index fingerprint (only when it isn't `ollama`, so existing indexes stay valid), because two servers can give different vectors for the same model name.

## Bring-your-own embeddings in Chroma

**Decision:** collections are created with `embedding_function=None`, and vectors are always supplied by pocket-agent.

**Why:** Chroma's default embedding function would download an ONNX model on first use, which breaks the offline promise and would mix two embedding spaces. It also allows the task prefixes that `nomic-embed-text` (`search_document:` / `search_query:`) and `mxbai-embed-large` expect.

## Structure-aware chunking

**Decision:** split at markdown headings (including converted Word and HTML headings), then pack whole paragraphs. Only oversized paragraphs are cut by words.

**Why:** a fixed word window splits tables, lists and procedures mid-step, and loses the section context. Keeping the section path in metadata and in the embedded text helps retrieval ("descaling" matches the *Descaling* section) and gives readable citations.

**Trade-off:** chunk sizes vary. Plain text and PDFs with no blank-line paragraphs fall back to word windows.

## Word counts instead of a tokenizer

**Decision:** sizes are counted in words, using `WORDS_PER_TOKEN = 0.75`.

**Why:** a real tokenizer would be model-specific and add a dependency. The numbers are only used for chunk sizing and context budgeting, where an approximation is enough. `RESERVED_TOKENS = 1536` leaves headroom for the error.

## Hybrid retrieval with a standard-library BM25

**Decision:** every question runs a vector search and a BM25 keyword search, merged with reciprocal rank fusion (`k = 60`). BM25 is implemented in `search.py`, not taken from a library.

**Why:**
- Small local embedding models are weak at exact tokens such as part numbers, error codes (`E-17`) and names. BM25 catches these.
- Reciprocal rank fusion merges the two lists without calibrating BM25 scores against cosine distances.
- The implementation is about 60 lines, so it doesn't justify a dependency.

**Trade-off:** the tokenizer's stemmer is a small English suffix stripper. Stopwords cover English, Greek, German, French, Spanish and Italian. Words that mean something in English (German "die", "war"; Spanish "son") are left out on purpose.

## A saved keyword index

**Decision:** after the BM25 index is built, its word counts are saved to `keywords.json` with a stamp: `index.json`'s size and mtime_ns, the chunk count, and a format version. A later process with the same stamp loads it instead of rebuilding it.

**Why:** `ask` starts a new process for every question, so the index was rebuilt every time: 3.6 s for 20,000 chunks, against 0.24 s from the saved file. Every `update` that changes anything rewrites `index.json`, so the stamp changes whenever the chunks might have.

**Trade-off:** the file roughly doubles the disk space of the chunk text. It's written atomically (temporary file, then rename), a damaged file is ignored and rebuilt, and failing to write it never fails a question.

## Optional LLM reranking

**Decision:** with `rerank: true`, the top 12 fused passages are shown to the chat model, which returns a JSON list of passage numbers, best first. Passages it leaves out are dropped. Any failure (exception, empty or unparseable reply) keeps the original order.

**Why:** a dedicated cross-encoder would need a new dependency or a model Ollama doesn't serve. The chat model is already loaded and judges relevance well. It's off by default because it adds one model call per question.

## Two-sided relevance gate and a hard "not found"

**Decision:**
- A vector hit is relevant only if `distance ≤ min(max_distance, best_distance + 0.2)`.
- A keyword hit is relevant only if it covers at least half of the question's IDF-weighted terms.
- If nothing passes and tools are off, the agent returns `I couldn't find this in your files.` without calling the model.

**Why:** small models answer from irrelevant context with confidence. Not calling the model at all is the only reliable way to prevent a made-up answer. The relative margin drops loosely related passages when a clearly better one exists.

**Trade-off:** the defaults (`0.7`, `0.2`, `0.5`) are heuristics and haven't been tuned against real `nomic-embed-text` runs. `max_distance` is configurable per agent, and `/sources` exposes the scores for tuning.

## Explicit `num_ctx`

**Decision:** every chat request sends `options={"num_ctx": context_window, "temperature": temperature}`, and retrieved passages are trimmed to fit.

**Why:** Ollama's default context window can be smaller than the prompt. The prompt then gets cut from the start, which is where the documents are, and the model answers without its context and without any error.

## Incremental indexing with a settings fingerprint

**Decision:** files are re-embedded only when their SHA-256 changes (checked after a cheap mtime/size comparison). `index.json` stores a fingerprint of `INDEX_VERSION`, `embed_model`, `chunk_size` and `chunk_overlap`; a mismatch rebuilds the whole collection.

**Why:** embedding is the slow step. Vectors from different models or chunkings can't share a collection, so a full rebuild is the only correct reaction to those changes. `INDEX_VERSION` lets code changes to chunking trigger the same rebuild.

## Safety as layered, default-deny policy

**Decisions:**
- Permission levels `read < write < modify`, `read` by default, and no delete permission at all.
- Defence in depth: the model is only offered tools its level allows (`tools_for`), *and* every tool calls `Guard.check`, *and* `run_tool` denies unknown tool names.
- The sandbox refuses `..` even when the path would resolve inside the folder, follows symlinks before the containment check, and blocks hidden path parts (`.git`, `.ssh`).
- `write_note` never overwrites. Changing existing files needs `modify`, which asks for confirmation on every action.
- Every decision, allowed or denied, is logged as JSONL.

**Why:** prompt injection can't be fully prevented in the prompt. The `<document>` wrapping and `SAFETY_RULES` reduce the risk, and the policy layer makes a fooled model harmless. `tests/test_tools.py::test_injected_instructions_cannot_write_or_escape` drives a fake model through the injection document and asserts that every attempt is denied.

**`append_to_file`**, the only `modify` tool, appends but never rewrites: an append is easy to undo by hand. It accepts only plain-text extensions, so a PDF can't be corrupted. It checks that the file exists before asking, so the user only sees real changes, and the question includes a preview of the text. Front ends without a person at the keyboard (scripts, the web UI) answer no.

## Data stays in tags, tags get escaped

**Decision:** retrieved chunks and tool results are wrapped in `<document ...>` tags. Any `<document` or `</document` inside them is escaped, and attribute values (file names, headings) are entity-escaped.

**Why:** without escaping, a document could close the tag early and inject text that looks like a user turn.

## Non-streaming tool rounds

**Decision:** tool-calling rounds use non-streaming requests; the final answer is emitted in one piece. Plain retrieval answers stream.

**Why:** parsing tool calls out of a stream adds complexity for little gain, since tool-mode answers come after several model round trips anyway.

## File readers without new dependencies

**Decision:** `.xlsx`, `.pptx`, `.odt`, `.ods`, `.odp` and `.epub` are read with `zipfile` and `xml.etree`. Only OCR adds packages, and only as the optional `ocr` extra.

**Why:** these formats are zip files of XML, and reading their text needs a few dozen lines each. Libraries such as `openpyxl` or `python-pptx` would add several dependencies to every install, for a feature many users never need. The test fixtures were made with those libraries, so the readers are tested against real files.

**Trade-offs:**
- Formulas are read as their last saved value, and charts and images are ignored.
- OCR needs the Tesseract program, which `pip` can't install, so `doctor` reports whether it's available.
- PDFs that gave no text are marked in `index.json`, so installing OCR later only re-reads those files.

## Export as the agent folder, import with a whitelist

**Decision:** an export is a zip of the agent's own folder, without `actions.log`. Import accepts only `agent.yaml`, `db/`, `index.json` and `keywords.json`. It refuses absolute paths, `..`, backslashes, drive names and links, and caps the unpacked size, before writing anything. It unpacks into a temporary folder inside the agents folder and renames it into place.

**Why:** shipping the vector store means nothing is re-embedded. Because `index.json` stores relative paths and content hashes, the first `update` on the new computer only hashes the files. Zip files are a classic way to write outside a target folder ("zip slip"), so every check happens before the first byte is written.

## Web UI on the standard library

**Decision:** `pocket-agent web` uses `http.server`, not Gradio or Streamlit. It listens on `127.0.0.1`, checks the `Host` header, requires a per-start token on every POST, and sends a strict Content-Security-Policy. Page, script and style are strings inside `web.py`. Answers are rendered by a small markdown renderer that only creates elements and sets `textContent`.

**Why:**
- Gradio and Streamlit are large dependencies with their own network behaviour.
- A server on `127.0.0.1` is still reachable by websites open in the same browser. The Host check stops DNS rebinding. The token stops cross-site requests, because other sites can't read the page that contains it. The CSP stops anything from loading from elsewhere.
- Model output can repeat any text from a document, so it must never become HTML.

**Trade-off:** one conversation per server, with requests handled one at a time under a lock. It's meant for one person on one computer.

## The app: a local web page, packaged as a desktop app

**Decision:** the guided setup and multi-agent chat (`app.py`) are a local web server plus a plain HTML/JavaScript page, reusing `web.py`'s protections. `desktop.py` shows that page in a pywebview window when available (optional `desktop` extra), otherwise in the browser. The double-click apps are PyInstaller builds of the same code, made by GitHub Actions on each system.

**Why:**
- One front end serves three uses: `pocket-agent app`, the window, and the packaged apps. No second UI toolkit to keep in step.
- The standard library is enough on the server side, so the default install doesn't grow. pywebview uses the system's own web view (Edge WebView2 on Windows, WebKit on macOS) instead of shipping a browser like Electron would.
- The setup can't run Ollama's installer for the user (it needs admin rights and differs per system), so it shows the exact steps, can start an installed Ollama, and checks again until it answers.
- Models are recommended from a short fixed list by memory and disk, with a 10% slack because computers sold as "16 GB" report about 15.7 GB.
- The folder window is tkinter in its own process. A browser never reveals a folder's real path, and on macOS a window must be opened from a program's main thread, which the web server's request threads are not.
- Each request runs inside `llm.using(...)` (per thread) instead of changing the global server, because one app serves agents on different servers at the same time.

**Trade-offs:**
- The apps are large (70–100 MB to download, about 200 MB unpacked, mostly ChromaDB and its dependencies) and unsigned; Windows and macOS warn on first start. Signing needs paid certificates.
- PyInstaller only builds for the system it runs on, hence a three-system workflow. The macOS build is for Apple Silicon.
- The app never runs tools that change files, because it can't ask first like the terminal does.

**Rejected:** Electron or Tauri (a second language and toolchain), a Tk or Qt interface (looks dated, or a large dependency, and duplicates the web page), and running the installer for the user (needs admin rights, risky to automate).

## CLI ergonomics

- **Typer + rich:** typed options and help for free; `rich` gives prompts, progress bars and live markdown. `AnswerPrinter` switches to plain text when stdout isn't a terminal, so `ask` output stays clean in scripts.
- **Lazy imports:** `chromadb`, `pypdf` and `python-docx` are imported inside the functions that need them, so commands like `list`, `log` and `--help` start quickly.
- **Interactive vs scripted:** model downloads and "re-index now?" prompts are offered only when stdin is a TTY. Otherwise the command prints the fix and exits with code 1.
- **Agent names are folder names:** they are restricted to `^[A-Za-z0-9][A-Za-z0-9_-]{0,49}$`, and `delete_agent` checks that the target is directly inside the agents directory before calling `rmtree`.
- **The wizard refuses the home directory or a drive root** as the document folder, because indexing either is slow and exposes too much.

## Names: `pocket-agent` command, `pocket-agent-ai` on PyPI, `pocket_agent_ai` in Python

**Decision:** the project and its commands are called `pocket-agent`. The package on PyPI is `pocket-agent-ai`, and the Python package inside it is `pocket_agent_ai`.

**Why:** another project already uses `pocket-agent` on PyPI, with the Python package `pocket_agent`. PyPI refuses names that close, and two installed packages with the same Python package name overwrite each other. Matching the Python package to the PyPI name (`pocket-agent-ai` → `pocket_agent_ai`) means both projects can be installed side by side, and `pip show pocket-agent-ai` points to the code you import.

**Trade-off:** imports are a little longer (`from pocket_agent_ai.agent import Agent`). The commands people type, `pocket-agent` and `pocket-agent-app`, and the data folder `~/.pocket-agent` are unchanged.
