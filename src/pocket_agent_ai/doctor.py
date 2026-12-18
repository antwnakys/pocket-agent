"""`pocket-agent doctor`: check the setup and explain how to fix problems."""

from __future__ import annotations

import sys

from rich.markup import escape
from rich.table import Table

from . import config as cfg
from . import llm
from .ingest import indexed_files, scan_changes
from .readers import ocr_available
from .ui import console

OK, WARN, FAIL = "[green]✓[/green]", "[yellow]![/yellow]", "[red]✗[/red]"
INFO = "[dim]–[/dim]"  # neutral: an optional extra that is not installed


def run_doctor() -> bool:
    """Print a report. Returns False if something is broken."""
    table = Table("", "Check", "Details", show_lines=False)
    healthy = True

    def row(status: str, check: str, details: str = "") -> None:
        nonlocal healthy
        if status == FAIL:
            healthy = False
        table.add_row(status, check, escape(details))

    version = sys.version.split()[0]
    row(OK if sys.version_info >= (3, 10) else FAIL, "Python", version)

    installed = check_server(row)

    # OCR is optional: without it, scanned PDFs just give no text (a hint, not a failure).
    if ocr_available():
        row(OK, "OCR (optional)", "scanned PDFs will be read")
    else:
        row(
            INFO,
            "OCR (optional)",
            'not installed; scanned PDFs give no text. See "OCR" in docs/usage.md',
        )

    names = cfg.list_agents()
    if not names:
        row(WARN, "Agents", "none yet. Create one with: pocket-agent new")
    default = llm.current()
    for name in names:
        check_agent(name, installed, default, row)
    llm.connect(*default)

    console.print(table)
    if healthy:
        console.print("[green]Everything looks good.[/green]")
    else:
        console.print("[red]Some things need fixing (see above).[/red]")
    return healthy


def check_server(row) -> list[str] | None:
    """Check the model server in use. Returns its models, or None if unreachable."""
    label = "Model server" if llm.current()[0] == "openai" else "Ollama"
    try:
        installed = llm.list_models()
    except Exception:
        row(FAIL, label, llm.down_message())
        return None
    row(OK, label, f"running: {llm.server_label()}")
    if llm.is_remote():
        row(WARN, "Privacy", "the model server is on another computer: your documents go there")
    chats = [m for m in installed if not llm.is_embedding_model(m)]
    embeds = [m for m in installed if llm.is_embedding_model(m)]
    if chats:
        row(OK, "Chat models", ", ".join(chats))
    else:
        row(FAIL, "Chat models", f"none installed. Fix: {llm.missing_fix('llama3.2')}")
    if embeds:
        row(OK, "Embedding models", ", ".join(embeds))
    else:
        row(FAIL, "Embedding models", f"none installed. Fix: {llm.missing_fix('nomic-embed-text')}")
    return installed


def check_agent(name: str, installed: list[str] | None, default: tuple, row) -> None:
    label = f"Agent '{name}'"
    try:
        config = cfg.load_config(name)
    except Exception as error:
        row(FAIL, label, f"broken agent.yaml: {error}")
        return

    llm.use_config(config)
    if llm.current() != default:
        # This agent uses another server (e.g. LM Studio): ask that one.
        try:
            installed = llm.list_models()
        except Exception:
            row(FAIL, label, llm.down_message())
            return

    if not config.folder_path.is_dir():
        row(FAIL, label, f"folder is missing: {config.folder}")
        return

    if installed is not None:
        missing = [
            m
            for m in (config.model, config.embed_model)
            if llm.normalize(m) not in {llm.normalize(i) for i in installed}
        ]
        if missing:
            fixes = "; ".join(llm.missing_fix(m) for m in missing)
            row(FAIL, label, f"model not installed. Fix: {fixes}")
            return

    files = len(indexed_files(config))
    changes = scan_changes(config)
    if changes.settings_changed:
        row(WARN, label, f"index needs a rebuild. Run: pocket-agent update {name}")
    elif changes:
        row(
            WARN,
            label,
            f"{files} files indexed, {changes.count} changed since. "
            f"Run: pocket-agent update {name}",
        )
    else:
        extra = ", tools on" if config.tools else ""
        row(OK, label, f"{files} files, up to date, {config.model}, {config.permission}{extra}")
