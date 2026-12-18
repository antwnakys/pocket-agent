"""Small terminal helpers shared by the CLI and the wizard."""

from __future__ import annotations

import sys

from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    DownloadColumn,
    MofNCompleteColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
)
from rich.prompt import Confirm

from . import llm
from .config import AgentConfig
from .ingest import IngestResult, ingest
from .safety import ask_user

console = Console()


def is_interactive() -> bool:
    """True when a person is typing (not a script or a pipe)."""
    return sys.stdin.isatty()


def ensure_ollama_ready(*models: str, offer_pull: bool | None = None) -> bool:
    """Make sure the model server (usually Ollama) runs and the models are there.

    If a model is missing and someone is at the keyboard, offer to download
    it right away (Ollama only). Otherwise print what fixes it.
    """
    missing = llm.missing_models(*models)
    if missing is None:
        console.print(f"[red]✗[/red] {llm.down_message()}")
        return False
    if offer_pull is None:
        offer_pull = is_interactive()
    offer_pull = offer_pull and llm.can_pull()
    for model in missing:
        if offer_pull and Confirm.ask(
            f"Model [bold]{model}[/bold] isn't downloaded yet. Download it now?", default=True
        ):
            if pull_with_progress(model):
                continue
        console.print(
            f"[red]✗[/red] Model '{model}' is not available.\n  Fix: {llm.missing_fix(model)}"
        )
        return False
    return True


def pull_with_progress(model: str) -> bool:
    """Download a model with a progress bar. Returns True on success."""
    try:
        with Progress(
            TextColumn(f"[bold blue]Downloading {model}"),
            BarColumn(),
            DownloadColumn(),
            TimeRemainingColumn(),
            TextColumn("[dim]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("", total=None)

            def on_progress(status: str, completed: int, total: int) -> None:
                if total:
                    progress.update(task, completed=completed, total=total, description="")
                else:
                    progress.update(task, description=status)

            llm.pull(model, on_progress=on_progress)
    except Exception as error:
        console.print(f"[red]✗[/red] Download failed: {error}")
        return False
    console.print(f"[green]✓[/green] Downloaded {model}")
    return True


def ingest_with_progress(config: AgentConfig) -> IngestResult:
    """Run ingest() and show a progress bar while it works."""
    with Progress(
        TextColumn("[bold blue]Reading files"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task("", total=None)

        def on_progress(name: str, done: int, total: int) -> None:
            progress.update(task, completed=done, total=total, description=name)

        result = ingest(config, on_progress=on_progress)

    console.print(f"[green]✓[/green] {result.summary()}")
    for name, error in result.failed.items():
        console.print(f"  [yellow]![/yellow] Could not read {name}: {error}")
    for name in result.empty:
        hint = (
            " (a scanned PDF? see 'OCR' in docs/usage.md)" if name.lower().endswith(".pdf") else ""
        )
        console.print(f"  [yellow]![/yellow] No text found in {escape(name)}{hint}")
    return result


class AnswerPrinter:
    """Shows an answer as it streams in.

    In a real terminal: a "Thinking…" spinner until the first words arrive,
    then the answer is shown as nicely formatted markdown (bold, lists,
    tables) that updates live. When the output goes to a file or another
    program, it prints plain text instead.
    """

    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self.text = ""
        self.fancy = console.is_terminal
        self._status = None
        self._live = None

    def __enter__(self):
        if self.fancy:
            self._status = console.status("[dim]Searching your files…[/dim]", spinner="dots")
            self._status.start()
        elif self.prefix:
            console.print(self.prefix, end="")
        return self

    def on_token(self, piece: str) -> None:
        self.text += piece
        if not self.fancy:
            # markup=False: the model's text could contain [brackets] that
            # rich would otherwise read as colour codes.
            console.print(piece, end="", markup=False, highlight=False)
            return
        if self._live is None:
            from rich.live import Live

            self._stop_status()
            if self.prefix:
                console.print(self.prefix)
            self._live = Live(console=console, refresh_per_second=12, vertical_overflow="visible")
            self._live.start()
        from rich.markdown import Markdown

        self._live.update(Markdown(self.text))

    def on_tool(self, description: str, allowed: bool) -> None:
        mark = "[green]✓[/green]" if allowed else "[red]✗ denied[/red]"
        console.print(f"[dim]  tool: {escape(description)}[/dim] {mark}", highlight=False)

    def confirm(self, question: str) -> bool:
        """Ask the user to allow a 'modify' action (used by the Guard).

        The spinner is paused while asking. Without a terminal (e.g. a
        script), nobody can answer, so the answer is always no.
        """
        if not is_interactive():
            console.print(f"[dim]  not allowed without a terminal to ask: {escape(question)}[/dim]")
            return False
        spinning = self._status is not None
        self._stop_status()
        try:
            return ask_user(question)
        finally:
            if spinning:
                self._status = console.status("[dim]Working…[/dim]", spinner="dots")
                self._status.start()

    def _stop_status(self) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None

    def __exit__(self, *exc) -> None:
        self._stop_status()
        if self._live is not None:
            self._live.stop()
        elif not self.fancy:
            console.print()


def print_sources(sources: list[str]) -> None:
    if sources:
        console.print("[dim]Sources:[/dim]")
        for number, source in enumerate(sources, start=1):
            console.print(f"[dim]  [{number}] {escape(source)}[/dim]", highlight=False)
