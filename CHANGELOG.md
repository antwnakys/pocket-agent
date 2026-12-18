# Changelog

## 0.1.0 (unreleased)

First release, published on PyPI as `pocket-agent-ai` (the command is `pocket-agent`, the Python package `pocket_agent_ai`).

### The app
- `pocket-agent app`: guided setup in the browser. It checks the computer (memory, disk, graphics), recommends a model that fits, shows how to install Ollama for your system and can start it, downloads the models with progress, lets you pick the folder in the system's folder window, and indexes it.
- The same app is where you chat with all your agents: sources you can open, New topic, Update, and Settings (model, purpose, instructions, tools, search options, delete).
- `pocket-agent-app`: the app in its own window with the `desktop` extra (pywebview), otherwise in the browser. `--self-test` checks an installation.
- Double-click apps for Windows, macOS (Apple Silicon) and Linux, built with PyInstaller by `.github/workflows/app.yml` and attached to each release. Not signed yet.

### Agents
- `pocket-agent new`: a wizard, or fully from options with `--yes`. It downloads missing Ollama models.
- Templates: `qa`, `notes`, `manual`, `clinic`, or your own instructions.
- `chat` (live markdown, `/sources`, `/reset`, `/update`), `ask` (plain text when piped, `--json` for scripts), `web` (local browser UI).
- `update` with `--watch`; `chat` and `ask --update` notice changed files.
- `export` / `import` to move an agent, with its index, to another computer.
- `eval` to score retrieval (hit rate, MRR, not-found) against questions with known answers.
- `doctor`, `list` (`--json` for scripts), `log`, `delete`, `version`.

### Retrieval
- Chunks follow headings and paragraphs; citations show file, page and section.
- Hybrid search: embeddings plus BM25 keywords, merged with reciprocal rank fusion. The keyword index is saved for fast startup.
- Relevance gates: if nothing relevant is found, the agent says so without calling the model.
- Optional reranking by the chat model (`rerank: true`).
- Stopwords for English, Greek, German, French, Spanish and Italian.

### Files
- PDF, DOCX, XLSX, PPTX, ODT, EPUB, HTML, CSV/TSV, subtitles (SRT, VTT), Jupyter notebooks, saved emails (EML), Rich Text (RTF), Markdown and other text files.
- Optional OCR for scanned PDFs: `pip install "pocket-agent-ai[ocr]"` plus Tesseract.
- Dates and times in Excel files are shown as dates, not as Excel's day numbers.
- Files without text are reported after indexing.

### Models
- Ollama (default), or any OpenAI-compatible server such as LM Studio or llama.cpp (`--provider openai --base-url ...`).

### Safety
- Read-only by default; permission levels `read` < `write` < `modify`; no delete.
- Tools are sandboxed to the agent's folder, and every call is logged to `actions.log`.
- `append_to_file` (`modify`) asks before every change; scripts and the web UI always refuse.
- Document text is passed as escaped data with rules against following instructions in it.
- The web UI listens on 127.0.0.1 only, checks the Host header, requires a per-start token, and sends a strict Content-Security-Policy.
