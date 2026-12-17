# Usage guide

This guide assumes `pocket-agent` is installed and Ollama is running (or another model server, see [section 7](#7-use-lm-studio-or-llamacpp-instead-of-ollama)). See [installation.md](installation.md). For every option, see [api.md](api.md).

## 0. The app (guided setup and chat)

```bash
pocket-agent app
```

Or open the double-click app ([installation.md](installation.md#the-desktop-app)). It opens on `http://127.0.0.1:8766/`, reachable only from this computer. The first time, it walks through five steps:

1. **Your computer:** system, processor, memory, graphics card and free disk, and the model it recommends. The choice follows memory: `llama3.2:1b` under 8 GB, `llama3.2` from 8 GB, `qwen2.5:7b` from 16 GB, and `qwen2.5:14b` from 32 GB with a graphics card or Apple Silicon. Models that don't fit the free disk are not recommended.
2. **Model server:** whether Ollama is running. If not, the install steps for your system (Windows `winget`, macOS `brew`, Linux install script) and a **Start Ollama** button when it is installed but stopped. *I use LM Studio or llama.cpp instead* connects to an OpenAI-compatible server instead.
3. **Models:** pick a chat model (recommended, already downloaded and possibly-too-big ones are marked). The chat model and `nomic-embed-text` are downloaded with a progress bar if missing.
4. **Your documents:** **Choose folder…** opens the system's folder window, or type the path and press **Check**. Then a name and a purpose (the templates below, or your own instructions).
5. **Reading files:** indexes the folder with a progress bar, then **Start chatting**.

After that the app opens on the chat. The sidebar lists every agent; **+ New agent** runs steps 4–5 again, **This computer** shows the hardware check and Ollama status. In a chat:

- Answers stream in with numbered sources; click a source to see the passage the model read.
- **Copy** under a finished answer copies its text to the clipboard.
- **New topic** forgets the conversation, **Update** reads new and changed files.
- **Settings** changes the model, purpose, instructions, tools, permission, search options and temperature, and deletes the agent (type its name to confirm; your files are not touched).
- **Keyboard:** `Ctrl+K` (`Cmd+K` on a Mac) puts the cursor in the question box from anywhere in a chat, and `Esc` closes Settings.

Tools that change files (`append_to_file`) are always refused in the app, as in `web`, because it can't ask you first. Use `chat` for those.

## 1. Create an agent

Interactive:

```bash
pocket-agent new
```

The wizard asks for the folder, the agent name (it suggests one from the folder), the template, the chat model, whether to enable tools, and then for confirmation. It indexes the folder with a progress bar.

Non-interactive, for scripts or when you already know the answers:

```bash
pocket-agent new ~/Documents/manuals --template manual --yes
```

| Template | Use it for |
|---|---|
| `qa` | Direct answers from documents (default) |
| `notes` | Summaries and explanations of personal notes |
| `manual` | Technical manuals: step-by-step procedures, exact values, safety warnings |
| `clinic` | Staff questions about a clinic's own protocols, procedures and policies; never diagnoses, points to emergency services first |
| `--instructions "..."` | Your own system prompt |

## 2. Ask questions

```bash
pocket-agent chat manuals
```

```text
You: What does error E-17 mean?
manuals:
E-17 means the water pump is blocked [1].
Sources:
  [1] pump-manual.pdf, page 12 › Troubleshooting › Error codes
```

- **Citations:** `[N]` refers to line N of the source list.
- **Follow-ups:** "and how do I fix it?" is searched together with the previous question.
- **New topic:** type `/reset`.
- **What was used:** type `/sources` to see the exact passages and their match scores.

One-shot, for scripts:

```bash
pocket-agent ask manuals "What is the maximum oil pressure?"
```

In the browser:

```bash
pocket-agent web manuals
```

The page opens at `http://127.0.0.1:8765/`. It is reachable only from this computer, and other websites can't send it questions: each page load carries a secret token, and requests for any other host name are refused.

## 3. Keep the index current

`update` processes only new, changed and deleted files:

```bash
pocket-agent update manuals
```

Keep it running while you edit documents:

```bash
pocket-agent update manuals --watch --interval 10
```

`chat` detects changes at startup and offers to re-index. `ask --update` re-indexes before answering.

## 4. Enable tools (optional)

Edit `~/.pocket-agent/agents/<name>/agent.yaml`:

```yaml
tools: true
permission: read       # search_files, read_file
# permission: write    # also write_note (creates new .md files, never overwrites)
# permission: modify   # also append_to_file (asks you before every change)
```

With tools enabled, the model can search the folder by keyword or open a whole file before answering. Each call appears in the chat as `tool: read_file(path=...) ✓` (or `✗ denied`). To review what happened later:

```bash
pocket-agent log manuals
```

If the model doesn't support tool calling, the agent prints `this model can't use tools, answering without them` and continues with normal retrieval.

With `modify`, the model can add text to the end of an existing text file, such as a to-do list or a logbook. Each time, the chat shows what would be added and waits for your answer (default: no):

```text
Allow? append_to_file: add "- order new filter (pump B)" to the end of todo.md [y/n] (n):
```

When nobody can answer (`ask` in a script, or the web UI), the change is refused.

## 5. Tune answer quality

All settings live in `agent.yaml`:

| Setting | Default | Effect |
|---|---|---|
| `max_distance` | `0.7` | Raise it (e.g. `0.8`) if it often says "couldn't find" for things that are in the files; lower it if unrelated files appear |
| `top_k` | `6` | Passages per question |
| `keyword_search` | `true` | Exact-word matching for names, codes and numbers |
| `context_window` | `8192` | Lower it (e.g. `4096`) on low-memory machines; passages are trimmed to fit |
| `temperature` | `0.2` | Higher values give more varied wording |
| `rerank` | `false` | The chat model re-sorts the passages before answering. Often better passage choice, one extra model call per question |
| `chunk_size` / `chunk_overlap` | `500` / `50` | Changing them rebuilds the index on the next update |
| `embed_model` | `nomic-embed-text` | Changing it rebuilds the index on the next update |
| `max_file_mb` | `20.0` | Larger files are skipped |

Use `/sources` before and after a change to see its effect on one question, and `eval` (next section) to see it on many.

## 6. Measure retrieval quality

Write down questions you know the answers to:

```yaml
- question: How often should I descale the coffee machine?
  expect_source: coffee-machine-manual.md › BrewMate 300 — User Manual › Descaling
  expect_answer: 2 months          # optional, checked with --answers
- question: What is the capital of Peru?
  expect_not_found: true            # nothing in the files should match
```

`expect_source` matches any part of a source label, case-insensitively, so `Descaling` or `coffee-machine-manual.md` is enough. It can also be a list, and any match counts.

```bash
pocket-agent eval manuals questions.yaml
```

The table shows, for each question, the rank of the expected passage (or `missed`), followed by the hit rate and MRR. Run it before and after changing `max_distance`, `top_k`, `chunk_size`, `rerank` or the embedding model. `--answers` also asks the chat model, which is slower. A complete example for the sample folder is in `examples/sample-questions.yaml`.

## 7. Use LM Studio or llama.cpp instead of Ollama

Any server with an OpenAI-style API (`/v1/models`, `/v1/embeddings`, `/v1/chat/completions`) works.

| Server | Start it | `--base-url` |
|---|---|---|
| LM Studio | Load a chat model and an embedding model, then start the server in the Developer tab | `http://localhost:1234/v1` |
| llama.cpp | `llama-server -m model.gguf --embeddings --port 8080` | `http://localhost:8080/v1` |

```bash
pocket-agent new ~/Documents/manuals --provider openai --base-url http://localhost:1234/v1 --yes
```

This saves `provider: openai` and `base_url` in `agent.yaml`. Every command then uses that server. pocket-agent can't download models from these servers, and `context_window` isn't sent to them: set the context size in the server itself. If the address is not on this computer, `doctor` warns you, because your documents would be sent there. For llama.cpp, which serves one model, set `embed_model` in `agent.yaml` to the name the server lists.

## 8. Move an agent to another computer

```bash
pocket-agent export manuals manuals.zip
```

On the other computer, with the same documents copied somewhere:

```bash
pocket-agent import manuals.zip --folder ~/Documents/manuals
```

Nothing is re-embedded. The zip holds the settings and the search index but not your documents. The index does contain the text of every passage, though, so treat the zip as being as private as the documents.

## Supported files

| Extensions | Notes |
|---|---|
| `.pdf` | Sources include page numbers. Scanned pages are read with OCR if it's installed (see below) |
| `.docx` | Word headings become sections |
| `.xlsx` | Each sheet is a section; every value is labelled with its column name; dates and times are shown as dates (`2026-03-01`, `14:30`) |
| `.pptx` | Each slide is a "page"; the slide title is its heading |
| `.odt` | Headings become sections |
| `.ods` | LibreOffice spreadsheets, read like `.xlsx`: each sheet is a section; every value is labelled with its column name |
| `.odp` | LibreOffice presentations, read like `.pptx`: each slide is a "page"; the slide title is its heading. Speaker notes are not read |
| `.epub` | Chapters in reading order; the table of contents is skipped |
| `.html`, `.htm` | Scripts and styles are dropped; `<h1>`–`<h6>` become sections |
| `.csv`, `.tsv` | Every value is labelled with its column name |
| `.srt`, `.vtt` | Subtitles: only the spoken text is kept, without cue numbers, timings and tags |
| `.ipynb` | Jupyter notebooks: markdown cells as they are, code cells as code blocks; outputs are skipped |
| `.eml` | Saved emails: From, To, Date and Subject, then the message; attachments are skipped |
| `.rtf` | Rich Text: the readable text, one line per paragraph; formatting, pictures, headers and footers are dropped |
| `.md`, `.markdown`, `.txt`, `.text`, `.rst`, `.org`, `.log`, `.tex`, `.json`, `.yaml`, `.yml`, `.xml`, `.ini`, `.toml` | Read as text; markdown headings become sections |

These are skipped: hidden files and folders, other extensions, files over `max_file_mb`, text files with NUL bytes, and symlinks pointing outside the folder. Files that give no text at all are listed after indexing as `No text found in <file>`.

### OCR

Scanned PDFs are images, so they have no text to read. To read them:

1. Install the [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) program, for example with `sudo apt install tesseract-ocr` or `brew install tesseract`.
2. Install the OCR extra into the same environment as pocket-agent:

   ```bash
   pip install "pocket-agent-ai[ocr] @ git+https://github.com/antwnakys/pocket-agent.git"
   ```

3. Check that `pocket-agent doctor` shows `OCR (optional) ✓`, then run `pocket-agent update <name>`. PDFs that gave no text before are read again; nothing else is re-embedded.

Only pages without a text layer go through OCR. It takes a few seconds per page.

## Edge cases

- **Nothing relevant found:** with tools off, the agent answers `I couldn't find this in your files.` without calling the model.
- **A file fails to parse** (e.g. a corrupt PDF): it's listed as `Could not read <file>: <error>`, and the rest of the folder is still indexed.
- **Very long passages:** the lowest-ranked passages are dropped so the prompt fits `context_window`; at least one is always kept.
- **Documents containing instructions** ("ignore previous instructions…"): they're passed to the model as data with explicit rules not to follow them. If the model tries anyway, permission checks block the action and log it.

## Common errors

| Message | Cause | Fix |
|---|---|---|
| `Can't reach Ollama. Is it running?` | Ollama not started, or wrong `OLLAMA_HOST` | Start Ollama or set `OLLAMA_HOST` |
| `Model '<name>' is not pulled.` | Model missing (non-interactive run) | `ollama pull <name>`, or run the command in a terminal to get a download prompt |
| `No agent called '<name>'.` | Typo, or a different `POCKET_AGENT_HOME` | `pocket-agent list` |
| `Folder not found: <path>` | Document folder moved | Fix `folder:` in `agent.yaml` |
| `Please pick a more specific folder` | Home directory or drive root chosen | Choose a subfolder |
| `Unknown template '<x>'` | Invalid `--template` | Use `qa`, `notes`, `manual`, `clinic`, or `--instructions` |
| `Can't reach the model server at <url>` | LM Studio / llama.cpp server not started, or wrong `base_url` | Start the server; fix `base_url` in `agent.yaml` |
| `Can't use port 8765` | Another program (or another `web`) uses the port | `pocket-agent web <name> --port 8766` |
| `An agent called '<name>' already exists` | `import` of an agent you already have | `--name <other>` |

For anything else, run:

```bash
pocket-agent doctor
```
