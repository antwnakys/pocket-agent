<p align="center">
  <img src="site/favicon.svg" width="72" alt="">
</p>

<h1 align="center">pocket-agent</h1>

<p align="center">
  <strong>Chat with your files, offline.</strong><br>
  Point it at a folder, ask questions, get answers that cite the exact file and page.<br>
  Runs on your own computer with Ollama. Nothing leaves your machine.
</p>

<p align="center">
  <a href="https://pocketagent.me/download.html"><strong>Download the app</strong></a> ·
  <a href="https://pocketagent.me">Website</a> ·
  <a href="docs/usage.md">How to use it</a> ·
  <a href="https://github.com/antwnakys/pocket-agent/discussions">Questions</a>
</p>

<p align="center">
  <a href="https://github.com/antwnakys/pocket-agent/actions/workflows/ci.yml"><img src="https://github.com/antwnakys/pocket-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/runs-100%25%20offline-2c5a4b" alt="Runs 100% offline">
</p>

![The app answering a question with numbered sources](docs/app-chat.png)

- **Private:** your documents, the model and the search index all stay on your computer. It works with the Wi-Fi off.
- **Shows its sources:** every answer points to the file, page and section it came from, so you can check it.
- **Safe by default:** agents only read, only inside their own folder, and every action is logged. Out of the box they cannot change or delete your files.
- **Easy to set up:** the app checks your computer, picks a model that fits, helps you install Ollama and downloads everything.
- **Reads your files:** PDF (including scanned, with OCR), Word, Excel, PowerPoint, OpenDocument, EPUB, Jupyter notebooks, subtitles (SRT, VTT), Markdown, HTML, CSV and plain text.

If you find it useful, a ⭐ helps other people find it. Questions and ideas are welcome in [Discussions](https://github.com/antwnakys/pocket-agent/discussions).

## 📚 Documentation
| | |
|---|---|
| [⚙️ Architecture](docs/architecture.md) | System design, components and flow |
| [📁 Structure](docs/structure.md) | Project organization and responsibilities |
| [🚀 Installation](docs/installation.md) | Requirements and steps to run the project |
| [🧠 Technical decisions](docs/decisions.md) | Trade-offs and design justifications |
| [📖 Usage guide](docs/usage.md) | How to use the project, flows and examples |
| [🔌 CLI reference](docs/api.md) | Every command, argument, option and exit code |
| [🧪 Testing](docs/testing.md) | How to run tests and coverage strategy |

---

## Description

`pocket-agent` turns a folder of documents into a local question-answering agent. It comes as a desktop app with guided setup, and as a Python CLI.

- **What it does:** indexes `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.odt`, `.ods`, `.odp`, `.epub`, `.md`, `.txt`, `.html`, `.csv` and other text files into a per-agent vector store. It answers questions with a local model, through [Ollama](https://ollama.com) or an OpenAI-compatible server such as LM Studio or llama.cpp, and cites the file, page and section behind every statement. You can use it in the terminal or in a local web page.
- **What problem it solves:** you can ask questions about private documents without sending them to a cloud service, and without an agent that can change or delete your files. Agents are read-only by default, sandboxed to their folder, and every tool action is logged.
- **Real use case:** technicians querying equipment manuals (`--template manual` quotes exact values and repeats safety warnings), or anyone searching their own notes, reports and spreadsheets offline.

## Quick start

### The app

The app checks your computer, recommends a model that fits it, helps you install Ollama, downloads the models, reads your folder, and then you chat with your agents, all in one window:

```bash
pocket-agent app
```

Or download the double-click app for Windows, macOS or Linux from the [releases page](https://github.com/antwnakys/pocket-agent/releases) (once a version is released), with no Python needed.

![Setup step 1: the app shows this computer's processor, memory, graphics and free disk, and recommends a model](docs/app-setup.png)


### The command line

```bash
pocket-agent new examples/sample-docs --name demo --template manual --yes
pocket-agent ask demo "How often should the coffee machine be descaled?"
```

```text
Descale the machine every 2 months, or every month in a hard-water area [1].
Sources:
  [1] coffee-machine-manual.md › BrewMate 300 — User Manual › Descaling
```

For an interactive session with `/sources`, `/reset` and `/update`:

```bash
pocket-agent chat demo
```

In the browser, served only on `127.0.0.1`:

```bash
pocket-agent web demo
```

![The pocket-agent web UI answering a question with a cited source](docs/web-ui.png)

To measure retrieval quality against questions with known answers:

```bash
pocket-agent eval demo examples/sample-questions.yaml
```

## Technologies used

| Category | Technology | Role |
|---|---|---|
| Language | Python ≥ 3.10 | Runtime |
| LLM runtime | Ollama, via the `ollama` package | Chat, embeddings, tool calling, model downloads |
| LLM runtime (alternative) | Any OpenAI-compatible server (LM Studio, llama.cpp), via `urllib` | Chat, embeddings, tool calling |
| Vector store | `chromadb` (`PersistentClient`) | One on-disk collection per agent, cosine distance |
| Keyword search | Standard library (`search.py`) | BM25 index and reciprocal rank fusion |
| Document parsing | `pypdf`, `python-docx`; `zipfile` + `xml.etree` for xlsx/pptx/odt/epub; `html.parser`, `csv` | Text extraction |
| OCR (optional extra) | `pytesseract`, `pypdfium2`, Tesseract | Text from scanned PDF pages |
| App and web UI | `http.server` (standard library), plain HTML/CSS/JavaScript | Guided setup, multi-agent chat, single-agent browser chat; answers streamed as NDJSON |
| Hardware check | Standard library (`/proc/meminfo`, `sysctl`, `ctypes`, `nvidia-smi`) | Memory, disk and GPU, to recommend a model |
| Desktop window (optional extra) | `pywebview` | Shows the app in its own window instead of a browser tab |
| Installers | PyInstaller, GitHub Actions | Double-click apps for Windows, macOS and Linux |
| CLI and terminal UI | `typer`, `rich` | Commands, prompts, progress bars, live markdown |
| Configuration | `pyyaml` | One `agent.yaml` per agent |
| Tooling | `pytest`, `pytest-cov`, `ruff`, GitHub Actions | Tests, lint, coverage; CI on Linux (Python 3.10, 3.12, 3.13), Windows and macOS |

## Quick installation

**Without Python:** download the app from the [releases page](https://github.com/antwnakys/pocket-agent/releases) and open it. It walks you through the rest. The apps are not signed, so the first time Windows and macOS ask you to confirm: see [docs/installation.md](docs/installation.md#the-desktop-app).

**With Python:**

1. Install and start [Ollama](https://ollama.com).
2. Install the package:

   ```bash
   pip install git+https://github.com/antwnakys/pocket-agent.git
   ```

3. Run `pocket-agent app` for guided setup, or `pocket-agent new` in the terminal. Both download any missing models for you.

Once released on PyPI, step 2 becomes `pip install pocket-agent-ai`. The package is called `pocket-agent-ai` because `pocket-agent` was taken; the command is still `pocket-agent`.

To read scanned PDFs as well, install the OCR extra and the [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) program:

```bash
pip install "pocket-agent-ai[ocr] @ git+https://github.com/antwnakys/pocket-agent.git"
```

Full steps, verification and development setup: [docs/installation.md](docs/installation.md).

## Architecture (summary)

A Typer CLI (`cli.py`), the app server (`app.py`, with `hardware.py` for setup) and the single-agent web server (`web.py`) drive three pipelines. `desktop.py` shows the app in a window and is what the packaged apps run.

- **Ingest** (`ingest.py`, `readers.py`) walks the folder, extracts text, cuts it into chunks that follow headings and paragraphs, and embeds the chunks into ChromaDB. A SHA-256 index means only changed files are processed again.
- **Answer** (`agent.py`) runs a vector search and a BM25 keyword search (`search.py`), merges the results with reciprocal rank fusion, filters out irrelevant passages, optionally lets the model rerank them, and sends numbered passages to the model, which streams back a cited answer.
- **Tools** (`tools/`), when enabled, go through a `Guard` (`safety.py`) that enforces permission level and folder sandbox, asks before any change to an existing file, and logs every call.

All model calls go through `llm.py`, which talks to Ollama or, through `openai_compat.py`, to an OpenAI-compatible server.

Details: [docs/architecture.md](docs/architecture.md).

## Project structure

```text
src/pocket_agent_ai/
├── cli.py            # commands
├── wizard.py         # `new` wizard
├── chat.py           # chat loop
├── app.py            # `app`: guided setup + chat with all agents
├── hardware.py       # computer specs, model recommendation, Ollama install help
├── desktop.py        # `pocket-agent-app`: the app in a window; packaged app entry
├── folder_picker.py  # the system's "choose a folder" window
├── static/           # the app's page (HTML, CSS, JavaScript)
├── web.py            # single-agent browser UI
├── config.py         # AgentConfig, templates, prompt rules
├── ingest.py         # chunk, embed, index
├── readers.py        # text extraction for every file type, OCR
├── search.py         # BM25 + rank fusion
├── agent.py          # retrieval, reranking and answering
├── evaluate.py       # `eval` scores
├── share.py          # `export` / `import`
├── llm.py            # model gateway (Ollama or OpenAI-compatible)
├── openai_compat.py  # LM Studio / llama.cpp client
├── safety.py         # permissions, sandbox, action log
├── doctor.py         # setup diagnostics
├── ui.py             # console rendering
└── tools/            # search_files, read_file, write_note, append_to_file
packaging/            # PyInstaller build script for the double-click apps
tests/                # pytest suite (no model server needed)
examples/             # sample documents and eval questions
```

Full tree and responsibilities: [docs/structure.md](docs/structure.md).

## License

MIT. See [LICENSE](LICENSE).
