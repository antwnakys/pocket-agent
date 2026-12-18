# Project structure

```text
pocket-agent/
├── .github/
│   ├── FUNDING.yml              # the Sponsor button (Ko-fi)
│   ├── ISSUE_TEMPLATE/          # bug report and feature idea forms
│   └── workflows/
│       ├── app.yml              # double-click apps (PyInstaller) for Windows/macOS/Linux
│       ├── pages.yml            # publishes site/ to GitHub Pages
│       ├── ci.yml               # ruff, pytest + coverage on Linux/Windows/macOS; package build
│       └── release.yml          # PyPI trusted publishing on v* tags
├── docs/                        # this documentation
├── examples/
│   ├── README.md                # how to try the sample folder
│   ├── sample-questions.yaml    # `eval` questions for the sample folder
│   └── sample-docs/
│       ├── coffee-machine-manual.md
│       ├── recipes/
│       │   └── lentil-soup.md
│       └── team-notes.txt
├── packaging/
│   ├── build.py                 # PyInstaller options for every system
│   └── pocket_agent_app.py      # entry script of the packaged app
├── site/                        # the website (GitHub Pages): index.html, download.html
├── src/
│   └── pocket_agent_ai/
│       ├── __init__.py          # __version__
│       ├── cli.py               # Typer app and all commands
│       ├── wizard.py            # `new`: prompts, option handling, model downloads
│       ├── chat.py              # interactive chat loop and slash commands
│       ├── app.py               # `app`: setup API and chat with all agents
│       ├── hardware.py          # computer specs, model recommendation, Ollama install help
│       ├── desktop.py           # `pocket-agent-app`: window or browser; packaged app entry
│       ├── folder_picker.py     # tkinter folder window, run as its own process
│       ├── static/              # app.html, app.js, app.css (the app's page)
│       ├── web.py               # `web`: single-agent browser UI; SecureHandler shared with app.py
│       ├── config.py            # AgentConfig, templates, prompt rules, agent storage
│       ├── ingest.py            # file discovery, chunking, indexing
│       ├── readers.py           # text extraction for every file type, OCR
│       ├── search.py            # tokenizer, stopwords, BM25, reciprocal rank fusion
│       ├── agent.py             # retrieval, reranking, prompts, answers, tool loop
│       ├── evaluate.py          # `eval`: question files and scores
│       ├── share.py             # `export` / `import`
│       ├── llm.py               # model gateway: Ollama or OpenAI-compatible
│       ├── openai_compat.py     # urllib client for LM Studio, llama.cpp, ...
│       ├── safety.py            # permissions, sandbox, Guard, action log
│       ├── doctor.py            # `doctor` diagnostics
│       ├── ui.py                # console, progress bars, AnswerPrinter
│       └── tools/
│           ├── __init__.py      # ALL_TOOLS, tools_for, run_tool
│           ├── base.py          # Tool and ToolContext dataclasses
│           └── files.py         # search_files, read_file, write_note, append_to_file
├── tests/
│   ├── conftest.py              # fake embedder, isolated data dir, fixtures, PDF builder
│   ├── data/
│   │   ├── injection.md         # prompt-injection test document
│   │   ├── parts.xlsx, briefing.pptx, rules.odt, stories.epub   # real files for the readers
│   │   ├── dates.xlsx, dates-1904.xlsx   # dates and times in Excel's two calendars
│   │   └── parts.ods, briefing.odp   # the .xlsx and .pptx above, saved by LibreOffice
│   └── test_*.py                # one file per module area
├── .gitignore
├── CHANGELOG.md
├── CONTRIBUTING.md              # how to set up, test and send a pull request
├── demo.tape                    # VHS script that records docs/demo.gif
├── LICENSE                      # MIT
├── pyproject.toml               # metadata, dependencies, entry point, ruff/pytest config
├── README.md
└── TODO.md                      # roadmap and progress
```

## Layers

| Layer | Modules | May depend on |
|---|---|---|
| Interface | `cli.py`, `wizard.py`, `chat.py`, `web.py`, `app.py`, `static/`, `desktop.py`, `folder_picker.py`, `doctor.py`, `ui.py` | Everything below |
| System | `hardware.py` | Standard library only |
| Domain | `agent.py`, `ingest.py`, `readers.py`, `search.py`, `evaluate.py`, `share.py`, `tools/` | `config.py`, `safety.py`, `llm.py` |
| Policy | `safety.py`, `config.py` | Standard library, `pyyaml` |
| Gateway | `llm.py`, `openai_compat.py` | `ollama`, standard library |

The domain layer has no terminal output. Progress and streaming happen through callbacks (`on_progress`, `on_token`, `on_tool`) that the interface layer supplies. This keeps `agent.py` and `ingest.py` testable without a console.

## Folder responsibilities

### `src/pocket_agent_ai/`

The installable package (`[tool.setuptools.packages.find] where = ["src"]`). The console script `pocket-agent` maps to `pocket_agent_ai.cli:app`, and `pocket-agent-app` to `pocket_agent_ai.desktop:main`. `static/` is shipped as package data (`[tool.setuptools.package-data]`) and read with `importlib.resources`, which also works inside the packaged app.

- **`llm.py`** is the only place that talks to a model server (directly through `ollama`, or through `openai_compat.py`). Other modules take injectable functions (`embed_fn`, `chat_fn`, `tool_chat_fn`, `rerank_fn`), so tests never need a server.
- **`readers.py`** turns a file into `(page, text)` pairs. To support a new file type, add a reader there and its extension to `SUPPORTED_EXTENSIONS`.
- **`safety.py`** holds every file-access rule. Tools must call `Guard.check` before touching a path; they must not resolve paths themselves.
- **`static/app.js`** builds every element with `el()` and `textContent`. Don't use `innerHTML`: answers and file names come from documents, and a test checks the page never uses it.
- **`config.py`** owns the on-disk layout (`data_dir`, `agent_dir`) and the prompt text appended to every system prompt.

What does not belong here: anything that writes to the user's document folder outside a tool guarded by `Guard`.

### `packaging/`

Only for building the double-click apps; not part of the installed package. `build.py` lists what PyInstaller can't find by itself (the `static/` page, ChromaDB's dynamically loaded parts, package version metadata). When a new dependency loads modules by name, add it there and check with `--self-test`.

### `src/pocket_agent_ai/tools/`

Model-callable tools. Each `Tool` declares a name, a description, the permission level it requires, a parameter map and a function `func(ctx, **arguments) -> str`. Tools return text for the model and never raise to the caller: `run_tool` converts `PermissionDenied` and other exceptions into messages.

To add a tool: define it in `files.py` (or a new module), register it in `ALL_TOOLS`, and call `ctx.guard.check(...)` with the correct permission level.

### `tests/`

pytest suite, one file per area: agent, app, chat, cli, config, desktop, evaluate, hardware, ingest, openai_compat, readers, safety, search, share, tools, web. `conftest.py` provides:

- `isolated_home`: an autouse fixture that points `POCKET_AGENT_HOME` at a temp directory.
- `fake_embed`: a deterministic bag-of-words embedder.
- `docs` and `config`: a small document folder and a matching `AgentConfig`.
- `make_pdf`: writes a minimal multi-page PDF without extra dependencies.
- `default_model_server`: an autouse fixture that resets `llm.connect("ollama")` around each test.
- `symlink_or_skip`: creates a symlink, or skips the test where the OS doesn't allow it.

### `examples/`

Sample documents for trying the tool. `test_example_folder_ingests` keeps them parseable.

### `docs/`

Developer documentation. The user-facing summary lives in `README.md`.
