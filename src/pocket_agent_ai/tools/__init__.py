"""Agent tools. Read-only unless the agent's permission level allows more."""

from __future__ import annotations

from ..safety import PermissionDenied, has_permission
from .base import Tool, ToolContext
from .files import APPEND_TO_FILE, READ_FILE, SEARCH_FILES, WRITE_NOTE

ALL_TOOLS: dict[str, Tool] = {
    t.name: t for t in (SEARCH_FILES, READ_FILE, WRITE_NOTE, APPEND_TO_FILE)
}

__all__ = ["ALL_TOOLS", "Tool", "ToolContext", "run_tool", "tools_for"]


def tools_for(permission: str) -> list[Tool]:
    """Only the tools this permission level may use.

    The model never even hears about tools it isn't allowed to use.
    """
    return [t for t in ALL_TOOLS.values() if has_permission(permission, t.permission)]


def run_tool(name: str, arguments: dict, ctx: ToolContext) -> tuple[str, bool]:
    """Run a tool the model asked for. Returns (text for the model, allowed?).

    Never raises: problems are reported back to the model as text.
    """
    tool = ALL_TOOLS.get(name)
    if tool is None:
        # e.g. the model invents a "delete_file" tool after reading a nasty document
        ctx.guard.log(name, str(arguments.get("path", "")), allowed=False, reason="unknown tool")
        return f"There is no tool called {name!r}.", False
    try:
        args = {key: str(arguments.get(key, "")) for key in tool.parameters}
        return tool.func(ctx, **args), True
    except PermissionDenied as error:
        return f"Not allowed: {error}", False
    except Exception as error:  # a tool bug should not crash the chat
        return f"The tool failed: {error}", False
