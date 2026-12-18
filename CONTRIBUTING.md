# Contributing to pocket-agent

Thanks for wanting to help! Bug reports, ideas, docs fixes and code are all welcome.

## Found a bug or have an idea?

Open an [issue](https://github.com/antwnakys/pocket-agent/issues/new/choose) and pick **Bug report** or **Feature idea**. For a bug, the output of `pocket-agent doctor` helps a lot.

Just have a question, or want to show what you use it for? Post in [Discussions](https://github.com/antwnakys/pocket-agent/discussions) instead.

## Want to write code?

Issues labelled [**good first issue**](https://github.com/antwnakys/pocket-agent/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) are small and self-contained. Leave a comment saying you're taking one, so two people don't do the same work.

- **One issue at a time.** Claim one, and wait until its pull request is merged or closed before claiming the next, so there is something left for other newcomers.
- **AI-assisted contributions are welcome**, as long as you say so in the pull request and have reviewed the change yourself. You should be able to answer questions about it.

### Set up

You need Python 3.10 or newer. Ollama is **not** needed to run the tests.

```bash
git clone https://github.com/antwnakys/pocket-agent.git
cd pocket-agent
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

### Before you open a pull request

```bash
pytest
ruff check .
ruff format .
```

All three must pass; CI runs the same checks on Linux, Windows and macOS.

### How the code is laid out

- `src/pocket_agent_ai/` is the package. Start with [docs/structure.md](docs/structure.md), which says what each file does.
- `src/pocket_agent_ai/readers.py` turns files into text. Adding a file type usually means one function there plus a test.
- `src/pocket_agent_ai/static/` is the app's front end: plain HTML, CSS and JavaScript, with no build step.
- `tests/` uses fake models, so tests run in seconds without a model server. See [docs/testing.md](docs/testing.md).

### Style

- Keep it simple and readable; add a short comment where the *why* isn't obvious.
- No new dependencies without discussing it in an issue first. Most features can be built with the standard library.
- Add a test for every change in behaviour.
- One topic per pull request, with a short description of what changed and why.

## Safety rules

pocket-agent promises that agents are read-only by default and never leave their folder. Changes that touch `safety.py` or the tools in `tools/` need tests that prove those promises still hold.

## Code of conduct

Be kind and patient. Everyone was a beginner once.
