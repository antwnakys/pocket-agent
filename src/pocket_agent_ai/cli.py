"""The `pocket-agent` command line.

Each function decorated with @app.command() becomes a sub-command,
e.g. `def chat(...)` -> `pocket-agent chat <name>`.
"""

from __future__ import annotations

import typer
from rich.markup import escape
from rich.table import Table

from . import __version__, llm
from . import config as cfg
from .ingest import indexed_files, ingest, scan_changes
from .ui import (
    AnswerPrinter,
    console,
    ensure_ollama_ready,
    ingest_with_progress,
    is_interactive,
    print_sources,
)

app = typer.Typer(
    help="Create local AI agents that chat with your files. Runs offline on Ollama.",
    no_args_is_help=True,
    add_completion=False,
)


def load_or_exit(name: str) -> cfg.AgentConfig:
    try:
        config = cfg.load_config(name)
    except (FileNotFoundError, ValueError) as error:
        console.print(f"[red]✗[/red] {error}")
        raise typer.Exit(1) from None
    llm.use_config(config)  # Ollama, or the server named in agent.yaml
    return config


def make_agent(config: cfg.AgentConfig):
    """Check Ollama is ready, then create the Agent."""
    if not ensure_ollama_ready(config.model, config.embed_model):
        raise typer.Exit(1)
    from .agent import Agent  # imported late: loading ChromaDB takes a moment

    return Agent(config)


@app.command()
def new(
    folder: str = typer.Argument(None, help="Folder with your files (asked if missing)."),
    name: str = typer.Option(None, "--name", "-n", help="Agent name (default: from folder)."),
    template: str = typer.Option(None, "--template", "-t", help="qa, notes, manual or clinic."),
    instructions: str = typer.Option(None, "--instructions", help="Your own instructions."),
    model: str = typer.Option(None, "--model", "-m", help="Chat model to use."),
    tools: bool = typer.Option(None, "--tools/--no-tools", help="Let the agent use tools."),
    provider: str = typer.Option(
        None, "--provider", help="ollama (default) or openai (LM Studio, llama.cpp, ...)."
    ),
    base_url: str = typer.Option(
        None,
        "--base-url",
        help="Server address for --provider openai, e.g. http://localhost:1234/v1",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Use defaults, don't ask anything."),
) -> None:
    """Create a new agent: a short wizard, or fully from options (with --yes)."""
    from .wizard import Answers, WizardError, run_wizard

    given = Answers(
        folder=folder,
        name=name,
        template=template,
        instructions=instructions,
        model=model,
        tools=tools,
        provider=provider,
        base_url=base_url,
        yes=yes,
    )
    try:
        created = run_wizard(given)
    except WizardError as error:
        console.print(f"[red]✗[/red] {error}")
        raise typer.Exit(1) from None
    except (KeyboardInterrupt, EOFError):
        console.print("\nCancelled.")
        raise typer.Exit(1) from None
    if created is None:
        raise typer.Exit(1)


@app.command()
def doctor() -> None:
    """Check that everything is set up correctly, and say how to fix what isn't."""
    from .doctor import run_doctor

    if not run_doctor():
        raise typer.Exit(1)


@app.command("list")
def list_command(
    json_output: bool = typer.Option(False, "--json", help="Print the agents as JSON."),
) -> None:
    """Show all agents."""
    names = cfg.list_agents()
    if json_output:
        import json

        print(json.dumps([agent_summary(name) for name in names], indent=2, ensure_ascii=False))
        return
    if not names:
        console.print("No agents yet. Create one with: [bold]pocket-agent new[/bold]")
        return
    table = Table("Name", "Folder", "Model", "Permission", "Files")
    for name in names:
        try:
            c = cfg.load_config(name)
        except Exception as error:
            table.add_row(name, f"[red]broken config: {error}[/red]", "", "", "")
            continue
        table.add_row(c.name, c.folder, c.model, c.permission, str(len(indexed_files(c))))
    console.print(table)


def agent_summary(name: str) -> dict:
    """One agent as `list --json` prints it; a config that can't be read gives its error."""
    try:
        c = cfg.load_config(name)
    except Exception as error:
        return {"name": name, "error": str(error)}
    return {
        "name": c.name,
        "folder": c.folder,
        "model": c.model,
        "permission": c.permission,
        "files": len(indexed_files(c)),
    }


@app.command()
def chat(name: str) -> None:
    """Start chatting with an agent (type /help inside for commands)."""
    from .chat import offer_update, run_chat

    config = load_or_exit(name)
    agent = make_agent(config)
    if is_interactive():
        offer_update(config, agent)
    run_chat(config, agent)


@app.command()
def ask(
    name: str,
    question: str,
    update_first: bool = typer.Option(
        False, "--update", "-u", help="Re-read changed files before answering."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the answer and its sources as JSON."
    ),
) -> None:
    """Ask one question and print the answer (good for scripts)."""
    config = load_or_exit(name)
    agent = make_agent(config)
    if json_output:
        ask_as_json(config, agent, question, update_first)
        return
    if update_first:
        ingest_with_progress(config)
        agent.refresh()
    else:
        changes = scan_changes(config)
        if changes:
            console.print(
                f"[dim](Some files changed since the last update. "
                f"Use --update, or run: pocket-agent update {escape(name)})[/dim]"
            )
    printer = AnswerPrinter()
    with printer:
        agent.guard.confirm_fn = printer.confirm
        answer = agent.ask(question, on_token=printer.on_token, on_tool=printer.on_tool)
    print_sources(answer.sources)


def ask_as_json(config: cfg.AgentConfig, agent, question: str, update_first: bool) -> None:
    """`ask --json`: nothing but the JSON goes to standard output."""
    import json

    if update_first:
        ingest(config)  # no progress bar: it would mix into the JSON
        agent.refresh()
    elif scan_changes(config):
        typer.echo(
            "Some files changed since the last update. "
            f"Use --update, or run: pocket-agent update {config.name}",
            err=True,
        )
    # A script can't answer "Allow?", and the question would mix into the JSON.
    agent.guard.confirm_fn = lambda question: False
    answer = agent.ask(question)
    data = {"question": question, "answer": answer.text, "sources": source_details(answer)}
    print(json.dumps(data, indent=2, ensure_ascii=False))


def source_details(answer) -> list[dict]:
    """The answer's sources in citation order (the first one is [1]), as file, page and section."""
    by_label = {}
    for chunk in answer.chunks:
        by_label.setdefault(chunk.label, chunk)
    details = []
    for label in answer.sources:
        chunk = by_label.get(label)
        if chunk is None:
            # A file the agent opened with a tool: the label is its path.
            details.append({"file": label, "page": None, "section": None})
        else:
            details.append(
                {"file": chunk.source, "page": chunk.page or None, "section": chunk.section or None}
            )
    return details


@app.command()
def update(
    name: str,
    watch: bool = typer.Option(
        False, "--watch", "-w", help="Keep running and update whenever files change."
    ),
    interval: float = typer.Option(5.0, help="With --watch: seconds between checks."),
) -> None:
    """Re-read the agent's folder (only new or changed files are processed)."""
    config = load_or_exit(name)
    if not ensure_ollama_ready(config.embed_model):
        raise typer.Exit(1)
    try:
        ingest_with_progress(config)
        if watch:
            watch_folder(config, interval)
    except FileNotFoundError as error:
        console.print(f"[red]✗[/red] {error}")
        raise typer.Exit(1) from None


def watch_folder(config: cfg.AgentConfig, interval: float, rounds: int | None = None) -> None:
    """Check the folder every `interval` seconds; update when something changed.

    `rounds` limits the number of checks (used by the tests); None = forever.
    """
    import time

    console.print(f"[dim]Watching {escape(config.folder)} for changes. Press Ctrl+C to stop.[/dim]")
    try:
        while rounds is None or rounds > 0:
            time.sleep(interval)
            if scan_changes(config):
                ingest_with_progress(config)
            if rounds is not None:
                rounds -= 1
    except KeyboardInterrupt:
        console.print("\nStopped watching.")


@app.command("eval")
def eval_command(
    name: str,
    questions: str = typer.Argument(..., help="YAML file with questions (see docs/usage.md)."),
    answers: bool = typer.Option(
        False, "--answers", "-a", help="Also generate answers and check expect_answer."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print the results as JSON."),
    fail_under: float = typer.Option(
        None, "--fail-under", help="Exit with code 1 if the hit rate is below this (0-1)."
    ),
) -> None:
    """Measure how well the agent finds the right passages for known questions."""
    import json

    from .agent import Agent
    from .evaluate import load_cases, run_eval

    config = load_or_exit(name)
    try:
        cases = load_cases(questions)
    except Exception as error:  # missing file, YAML syntax error, wrong format
        console.print(f"[red]✗[/red] Can't read {escape(questions)}: {escape(str(error))}")
        raise typer.Exit(1) from None

    needed = [config.embed_model] + ([config.model] if answers else [])
    if not ensure_ollama_ready(*needed):
        raise typer.Exit(1)
    agent = Agent(config)
    report = run_eval(agent, cases, answers=answers)

    if json_output:
        data = {
            "scores": report.scores(),
            "cases": [
                {
                    "question": r.case.question,
                    "passed": r.passed,
                    "rank": r.rank,
                    "retrieved": r.retrieved,
                    "answer": r.answer,
                    "answer_ok": r.answer_ok,
                }
                for r in report.results
            ],
        }
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print_eval_report(report)

    if fail_under is not None and (report.hit_rate or 0.0) < fail_under:
        raise typer.Exit(1)


def print_eval_report(report) -> None:
    table = Table("#", "Question", "Expected", "Result", "Best passage")
    for number, r in enumerate(report.results, start=1):
        case = r.case
        if case.expect_not_found:
            expected = "nothing"
            outcome = "found nothing" if not r.retrieved else f"found {len(r.retrieved)}"
        elif case.expect_source:
            expected = ", ".join(case.expect_source)
            outcome = f"rank {r.rank}" if r.rank else "missed"
        else:
            expected, outcome = "-", "-"
        if r.answer_ok is not None:
            outcome += ", answer ok" if r.answer_ok else ", answer wrong"
        mark = "[green]✓[/green]" if r.passed else "[red]✗[/red]"
        table.add_row(
            str(number),
            escape(case.question[:60]),
            escape(expected),
            f"{mark} {escape(outcome)}",
            escape(r.retrieved[0] if r.retrieved else "-"),
        )
    console.print(table)
    labels = {
        "hit_rate": "Hit rate",
        "mrr": "MRR",
        "not_found_accuracy": "Not-found accuracy",
        "answer_accuracy": "Answer accuracy",
    }
    for key, value in report.scores().items():
        if value is not None:
            console.print(
                f"{labels[key]:<20} {value:.0%}"
                if key != "mrr"
                else f"{labels[key]:<20} {value:.2f}"
            )
    passed = sum(r.passed for r in report.results)
    console.print(f"{passed}/{len(report.results)} questions passed.")


@app.command()
def delete(
    name: str,
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation."),
) -> None:
    """Remove an agent. Your original files are never touched."""
    config = load_or_exit(name)
    console.print(
        f"This removes the agent [bold]{name}[/bold] (its settings, search index and log).\n"
        f"Your files in {config.folder} will [bold]not[/bold] be touched."
    )
    if not yes and not typer.confirm("Delete this agent?", default=False):
        console.print("Cancelled.")
        raise typer.Exit(1)
    cfg.delete_agent(name)
    console.print(f"[green]✓[/green] Agent {name} deleted.")


@app.command()
def web(
    name: str,
    port: int = typer.Option(8765, "--port", "-p", help="Port on this computer (127.0.0.1)."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the browser."),
) -> None:
    """Chat with an agent in your browser (only reachable from this computer)."""
    from .web import create_server

    config = load_or_exit(name)
    agent = make_agent(config)
    try:
        server, _ = create_server(agent, name, port)
    except OSError as error:
        console.print(f"[red]✗[/red] Can't use port {port}: {error}. Try --port 8766")
        raise typer.Exit(1) from None
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    console.print(f"[green]✓[/green] {escape(name)} is ready at [bold]{url}[/bold]")
    console.print("[dim]Only this computer can open it. Press Ctrl+C to stop.[/dim]")
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\nStopped.")
    finally:
        server.server_close()


@app.command("app")
def app_command(
    port: int = typer.Option(8766, "--port", "-p", help="Port on this computer (127.0.0.1)."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the browser."),
) -> None:
    """Open the app: guided setup and chat with all your agents, in your browser."""
    from .app import app_url, create_app_server

    try:
        server, _ = create_app_server(port)
    except OSError as error:
        console.print(f"[red]✗[/red] Can't use port {port}: {error}. Try --port 8767")
        raise typer.Exit(1) from None
    url = app_url(server)
    console.print(f"[green]✓[/green] pocket-agent is open at [bold]{url}[/bold]")
    console.print("[dim]Only this computer can open it. Press Ctrl+C to stop.[/dim]")
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\nStopped.")
    finally:
        server.server_close()


@app.command("export")
def export_command(
    name: str,
    file: str = typer.Argument(None, help="Zip file to write (default: NAME.zip)."),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite an existing file."),
) -> None:
    """Save an agent (settings + search index) to a zip, to move it to another computer."""
    from pathlib import Path

    from .share import export_agent

    config = load_or_exit(name)
    target = Path(file or f"{name}.zip").expanduser()
    if target.exists() and not force:
        console.print(
            f"[red]✗[/red] {escape(str(target))} already exists. Use --force to replace it."
        )
        raise typer.Exit(1)
    try:
        count = export_agent(config, target)
    except OSError as error:
        console.print(f"[red]✗[/red] Could not write {escape(str(target))}: {escape(str(error))}")
        raise typer.Exit(1) from None
    console.print(f"[green]✓[/green] Saved {count} files to {escape(str(target))}")
    console.print(
        "[dim]Your documents are not included, but the index holds their text: "
        "share this file only with people who may read them.[/dim]"
    )


@app.command("import")
def import_command(
    file: str = typer.Argument(..., help="A zip made with `pocket-agent export`."),
    folder: str = typer.Option(None, "--folder", help="Where the documents are on this computer."),
    name: str = typer.Option(None, "--name", "-n", help="Name for the imported agent."),
) -> None:
    """Add an agent from a zip made with `pocket-agent export`."""
    from .share import import_agent

    try:
        config = import_agent(file, folder=folder, name=name)
    except (OSError, ValueError) as error:
        console.print(f"[red]✗[/red] {escape(str(error))}")
        raise typer.Exit(1) from None
    console.print(f"[green]✓[/green] Imported agent [bold]{config.name}[/bold] for {config.folder}")
    console.print(f"Next: pocket-agent update {config.name}   (picks up any changed files)")


@app.command()
def log(
    name: str,
    last: int = typer.Option(50, "--last", "-n", help="How many recent actions to show."),
) -> None:
    """Show what the agent did: every file action, allowed or denied."""
    from .safety import read_log

    config = load_or_exit(name)
    entries = read_log(config.home / "actions.log")
    if not entries:
        console.print(f"Agent {name} has not used any tools yet.")
        return
    table = Table("Time", "Tool", "Path", "Result", "Reason")
    for entry in entries[-last:]:
        allowed = entry["result"] == "allowed"
        result = "[green]allowed[/green]" if allowed else "[red]denied[/red]"
        table.add_row(
            entry["time"],
            entry["tool"],
            escape(entry["path"]),
            result,
            escape(entry.get("reason", "")),
        )
    console.print(table)


@app.command()
def version() -> None:
    """Show the installed version."""
    console.print(f"pocket-agent {__version__}")


if __name__ == "__main__":
    app()
