"""The `pocket-agent new` wizard.

It asks a few questions, saves agent.yaml and reads the folder:
  1. Folder to use
  2. Agent name (suggested from the folder name)
  3. What the agent is for (template)
  4. Which Ollama model to use (offers to download one if none is installed)
  5. Confirm -> ingest files with a progress bar
(plus one optional yes/no: let the agent use read-only tools)

Every answer can also be given on the command line, e.g.
    pocket-agent new ~/Documents/manuals --template manual -y
Questions that were answered that way are skipped; with --yes the
remaining ones take their default answer, so no question is asked at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import llm
from .config import TEMPLATE_LABELS, TEMPLATES, AgentConfig, agent_dir, is_valid_name, save_config
from .ui import console, ingest_with_progress, pull_with_progress


class WizardError(Exception):
    """A problem that stops the wizard (the message says how to fix it)."""


@dataclass
class Answers:
    """What was already given on the command line (None = ask)."""

    folder: str | None = None
    name: str | None = None
    template: str | None = None
    instructions: str | None = None  # own instructions = "custom" template
    model: str | None = None
    tools: bool | None = None
    provider: str | None = None  # None = Ollama (or POCKET_AGENT_PROVIDER)
    base_url: str | None = None  # for provider "openai"
    yes: bool = False  # take the default for every question that is left


def run_wizard(given: Answers | None = None) -> AgentConfig | None:
    """Ask the questions and create the agent. Returns None if cancelled."""
    given = given or Answers()
    if not given.yes:
        console.print(Panel("Let's create a local AI agent. Press Ctrl+C at any time to cancel."))

    # Which model server? Ollama unless --provider (or POCKET_AGENT_PROVIDER) says otherwise.
    default_provider, default_url = llm.current()
    provider = given.provider or default_provider
    base_url = given.base_url if given.base_url is not None else default_url
    if provider == "ollama":
        base_url = ""  # Ollama's address comes from OLLAMA_HOST
    try:
        llm.connect(provider, base_url)
    except ValueError as error:
        raise WizardError(str(error)) from None
    try:
        installed = llm.list_models()
    except Exception:
        raise WizardError(llm.down_message()) from None

    # Searching needs an embedding model; get one first if there is none.
    embed_model = pick_embedding_model(installed) or offer_embedding_model(given.yes)

    folder = ask_folder(given)
    name = ask_name(given, folder)
    template, system_prompt = ask_template(given)
    model = ask_model(given, installed)
    tools = given.tools
    if tools is None:
        tools = (
            False
            if given.yes
            else Confirm.ask(
                "   Let the agent search and open files by itself (tools, read-only)?",
                default=False,
            )
        )

    config = AgentConfig(
        name=name,
        folder=str(folder),
        model=model,
        embed_model=embed_model,
        template=template,
        system_prompt=system_prompt,
        tools=tools,
        provider=provider,
        base_url=base_url,
    )

    # Step 5: confirm
    show_summary(config)
    if not given.yes and not Confirm.ask("Create this agent?", default=True):
        console.print("Cancelled. Nothing was saved.")
        return None

    path = save_config(config)
    console.print(f"[green]✓[/green] Saved settings to {path}")
    ingest_with_progress(config)
    console.print(
        f"\nDone! Start chatting with:  [bold]pocket-agent chat {name}[/bold]\n"
        f"Your agent is [bold]read-only[/bold]: it can read files in {folder} and nothing else."
    )
    return config


# --- models -------------------------------------------------------------------


def pick_embedding_model(installed: list[str]) -> str | None:
    """Prefer nomic-embed-text, otherwise any installed embedding model."""
    preferred = llm.RECOMMENDED_EMBED_MODEL[0]
    for model in installed:
        if llm.normalize(model) == llm.normalize(preferred):
            return preferred
    embedders = [m for m in installed if llm.is_embedding_model(m)]
    return embedders[0] if embedders else None


def offer_embedding_model(yes: bool) -> str:
    model, size = llm.RECOMMENDED_EMBED_MODEL
    if not llm.can_pull():
        raise WizardError(
            "The server has no embedding model loaded (a model with 'embed' in its name).\n"
            "  Fix: load one, e.g. nomic-embed-text, then try again."
        )
    console.print("To search your files, pocket-agent needs a small [bold]embedding model[/bold].")
    if yes or Confirm.ask(f"Download {model} ({size}) now?", default=True):
        if pull_with_progress(model):
            return model
    raise WizardError(f"No embedding model installed.\n  Fix: ollama pull {model}")


def ask_model(given: Answers, installed: list[str]) -> str:
    chat_models = [m for m in installed if not llm.is_embedding_model(m)]

    if given.model:  # named on the command line
        if llm.normalize(given.model) in {llm.normalize(m) for m in installed}:
            return given.model
        if llm.can_pull() and (
            given.yes or Confirm.ask(f"{given.model} isn't downloaded yet. Download it now?")
        ):
            if pull_with_progress(given.model):
                return given.model
        raise WizardError(
            f"Model '{given.model}' is not available.\n  Fix: {llm.missing_fix(given.model)}"
        )

    if chat_models:
        if given.yes:
            return chat_models[0]
        return ask_choice("[bold]4.[/bold] Which model should the agent use?", chat_models)

    if not llm.can_pull():
        raise WizardError("The server has no chat model loaded.\n  Fix: load one, then try again.")

    # Nothing installed yet: suggest a few good ones and download the choice.
    console.print("You don't have a chat model yet. Pick one to download:")
    labels = [f"{name}  ({size}) - {about}" for name, size, about in llm.RECOMMENDED_CHAT_MODELS]
    choice = labels[0] if given.yes else ask_choice("[bold]4.[/bold] Which model?", labels)
    model = llm.RECOMMENDED_CHAT_MODELS[labels.index(choice)][0]
    if pull_with_progress(model):
        return model
    raise WizardError(f"Could not download {model}.\n  Fix: ollama pull {model}")


# --- the other questions ------------------------------------------------------


def check_folder(answer: str) -> tuple[Path | None, str]:
    """(folder, "") if the folder is usable, else (None, reason)."""
    folder = Path(answer.strip().strip("'\"")).expanduser().resolve()
    if not folder.is_dir():
        return None, f"Folder not found: {folder}"
    if folder == Path.home().resolve() or folder == Path(folder.anchor):
        # Indexing a whole home folder or disk is slow and risky.
        return None, "Please pick a more specific folder (not your whole home or disk)."
    return folder, ""


def ask_folder(given: Answers) -> Path:
    if given.folder is not None:
        folder, problem = check_folder(given.folder)
        if folder is None:
            raise WizardError(problem)
        return folder
    while True:
        folder, problem = check_folder(Prompt.ask("[bold]1.[/bold] Folder with your files"))
        if folder:
            return folder
        console.print(f"  {problem}")


def suggest_name(folder: Path) -> str:
    """'My Manuals (2024)' -> 'my-manuals-2024'"""
    name = re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:50] or "agent"
    candidate, number = name, 2
    while (agent_dir(candidate) / "agent.yaml").exists():
        candidate = f"{name[:46]}-{number}"
        number += 1
    return candidate


def name_problem(name: str) -> str:
    if not is_valid_name(name):
        return "Use letters, digits, '-' or '_' only (no spaces)."
    if (agent_dir(name) / "agent.yaml").exists():
        return f"An agent called {name!r} already exists. Pick another name."
    return ""


def ask_name(given: Answers, folder: Path) -> str:
    if given.name is not None:
        if problem := name_problem(given.name):
            raise WizardError(problem)
        return given.name
    suggestion = suggest_name(folder)
    if given.yes:
        return suggestion
    while True:
        name = Prompt.ask("[bold]2.[/bold] Agent name", default=suggestion).strip()
        if problem := name_problem(name):
            console.print(f"  {problem}")
        else:
            return name


def ask_template(given: Answers) -> tuple[str, str]:
    """Returns (template_key, system_prompt)."""
    if given.instructions:
        return "custom", given.instructions
    if given.template is not None:
        if given.template not in TEMPLATES:
            choices = ", ".join(TEMPLATES)
            raise WizardError(f"Unknown template {given.template!r}. Choose one of: {choices}")
        return given.template, TEMPLATES[given.template]
    if given.yes:
        return "qa", TEMPLATES["qa"]

    keys = list(TEMPLATE_LABELS)
    labels = [TEMPLATE_LABELS[k] for k in keys]
    key = keys[labels.index(ask_choice("[bold]3.[/bold] What is the agent for?", labels))]
    if key == "custom":
        instructions = Prompt.ask("  Write the agent's instructions").strip()
        return key, instructions or TEMPLATES["qa"]
    return key, TEMPLATES[key]


def ask_choice(question: str, options: list[str]) -> str:
    """Show a numbered list and return the chosen option."""
    console.print(question)
    for i, option in enumerate(options, start=1):
        console.print(f"   {i}) {option}")
    choices = [str(i) for i in range(1, len(options) + 1)]
    answer = Prompt.ask("  Choose a number", choices=choices, default="1")
    return options[int(answer) - 1]


def show_summary(config: AgentConfig) -> None:
    table = Table(title="New agent", show_header=False)
    table.add_row("Name", config.name)
    table.add_row("Folder", config.folder)
    table.add_row("Purpose", TEMPLATE_LABELS.get(config.template, config.template))
    table.add_row("Model", config.model)
    table.add_row("Embeddings", config.embed_model)
    table.add_row("Tools", "on (read-only)" if config.tools else "off")
    table.add_row("Permission", "read-only")
    console.print(table)
