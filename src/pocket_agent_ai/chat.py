"""The interactive chat loop behind `pocket-agent chat <name>`.

Besides questions, you can type commands that start with "/":
  /help      show the commands
  /sources   show the passages the last answer was based on
  /reset     forget the conversation so far (start a new topic)
  /update    re-read the folder now
  /exit      stop (also: exit, quit, Ctrl+D)
Press Ctrl+C while an answer is being written to stop it.
"""

from __future__ import annotations

from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from .agent import Agent, Answer
from .config import AgentConfig
from .ingest import scan_changes
from .ui import AnswerPrinter, console, ingest_with_progress, print_sources

HELP = """[bold]Commands[/bold]
  /sources   show the passages the last answer was based on
  /reset     forget the conversation so far (start a new topic)
  /update    re-read the folder now
  /exit      stop (also: exit, quit, Ctrl+D)
Press Ctrl+C while an answer is being written to stop it."""


def offer_update(config: AgentConfig, agent: Agent | None = None) -> None:
    """If files changed since the last update, offer to re-read them."""
    changes = scan_changes(config)
    if not changes:
        return
    if changes.settings_changed:
        message = "The search index needs to be rebuilt (settings changed)."
    else:
        message = f"{changes.count} file(s) changed since the last update."
    if Confirm.ask(f"[yellow]{message}[/yellow] Update now?", default=True):
        ingest_with_progress(config)
        if agent:
            agent.refresh()


def run_chat(config: AgentConfig, agent: Agent) -> None:
    console.print(
        f"Chatting with [bold]{escape(config.name)}[/bold] about {escape(config.folder)}\n"
        "[dim]Type /help for commands, or 'exit' to stop.[/dim]\n"
    )
    last: Answer | None = None
    while True:
        try:
            question = Prompt.ask("[bold green]You[/bold green]").strip()
        except (KeyboardInterrupt, EOFError):
            console.print()
            break
        if not question:
            continue
        command = question.lower()
        if command in {"exit", "quit", ":q", "/exit", "/quit"}:
            break
        if command.startswith("/"):
            handle_command(command, config, agent, last)
            continue

        printer = AnswerPrinter(prefix=f"[bold blue]{escape(config.name)}[/bold blue]: ")
        try:
            with printer:
                agent.guard.confirm_fn = printer.confirm  # asks nicely during the spinner
                last = agent.ask(question, on_token=printer.on_token, on_tool=printer.on_tool)
        except KeyboardInterrupt:
            console.print("\n[dim](stopped)[/dim]\n")
            continue
        print_sources(last.sources)
        console.print()


def handle_command(command: str, config: AgentConfig, agent: Agent, last: Answer | None) -> None:
    if command == "/help":
        console.print(HELP)
    elif command == "/reset":
        agent.reset()
        console.print("[dim]OK, starting a new conversation.[/dim]")
    elif command == "/update":
        ingest_with_progress(config)
        agent.refresh()
    elif command == "/sources":
        show_passages(last)
    else:
        console.print(f"Unknown command {escape(command)}. Type /help to see the commands.")
    console.print()


def show_passages(answer: Answer | None) -> None:
    """Show exactly what the model read, and how well each passage matched."""
    if answer is None or not answer.chunks:
        console.print("No passages to show yet. Ask a question first.")
        return
    table = Table("#", "Source", "Match", "Passage", show_lines=True)
    for chunk in answer.chunks:
        number = answer.sources.index(chunk.label) + 1
        matches = []
        if chunk.distance is not None:
            matches.append(f"meaning {max(0.0, 1 - chunk.distance):.0%}")
        if chunk.keyword_coverage:
            matches.append(f"words {chunk.keyword_coverage:.0%}")
        snippet = " ".join(chunk.text.split())
        snippet = snippet[:300] + ("…" if len(snippet) > 300 else "")
        table.add_row(str(number), escape(chunk.label), "\n".join(matches), escape(snippet))
    console.print(table)
