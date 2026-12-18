"""Safety: keep the agent inside its folder and within its permissions.

Every tool goes through a Guard before it touches a file. The Guard:
  1. checks the agent's permission level is high enough for the action
  2. checks the path stays inside the agent's folder (no '..', no
     absolute paths elsewhere, no symlinks that point outside, no hidden files)
  3. for 'modify' actions, asks the user to confirm first
  4. writes every decision (allowed or denied) to actions.log
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .config import PERMISSION_LEVELS


class PermissionDenied(Exception):
    """The agent tried to do something it is not allowed to do."""


# ---------------------------------------------------------------------------
# Permission levels: read < write < modify  (there is no delete in v0.1)
# ---------------------------------------------------------------------------


def has_permission(granted: str, required: str) -> bool:
    """True if the `granted` level includes the `required` one.

    has_permission("write", "read")  -> True
    has_permission("read", "write")  -> False
    """
    if granted not in PERMISSION_LEVELS or required not in PERMISSION_LEVELS:
        return False  # unknown levels (e.g. "delete") are never allowed
    return PERMISSION_LEVELS.index(granted) >= PERMISSION_LEVELS.index(required)


# ---------------------------------------------------------------------------
# The folder sandbox
# ---------------------------------------------------------------------------


def is_inside(root: Path, path: Path) -> bool:
    """True if `path` (after resolving '..' and symlinks) is inside `root`."""
    root = Path(root).resolve()
    try:
        Path(path).resolve().relative_to(root)
        return True
    except ValueError:
        return False


def resolve_in_sandbox(root: Path, user_path: str) -> Path:
    """Turn a path given by the model into a safe absolute path inside `root`.

    Raises PermissionDenied if the path tries to leave the folder.
    """
    if not user_path or not str(user_path).strip():
        raise PermissionDenied("empty path")
    root = Path(root).resolve()
    given = Path(str(user_path).strip())

    if ".." in given.parts:
        raise PermissionDenied("'..' is not allowed in paths")

    candidate = given if given.is_absolute() else root / given
    # resolve() follows symlinks, so a link pointing outside is caught here.
    resolved = candidate.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        raise PermissionDenied("path is outside the agent's folder") from None

    if any(part.startswith(".") for part in relative.parts):
        raise PermissionDenied("hidden files and folders are off limits")
    return resolved


# ---------------------------------------------------------------------------
# The action log
# ---------------------------------------------------------------------------


def write_log(log_path: Path, tool: str, path: str, allowed: bool, reason: str = "") -> None:
    """Add one line to actions.log (one JSON object per line)."""
    entry = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "tool": tool,
        "path": path,
        "result": "allowed" if allowed else "denied",
        "reason": reason,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    entries = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))
    return entries


# ---------------------------------------------------------------------------
# The Guard: one object that the tools ask for permission
# ---------------------------------------------------------------------------


def ask_user(question: str) -> bool:
    """Default confirmation: ask in the terminal (answer 'no' by default)."""
    from rich.prompt import Confirm

    return Confirm.ask(f"[yellow]Allow?[/yellow] {question}", default=False)


class Guard:
    def __init__(
        self,
        folder: Path,
        permission: str,
        log_path: Path,
        confirm_fn: Callable[[str], bool] = ask_user,
    ):
        self.folder = Path(folder).resolve()
        self.permission = permission
        self.log_path = log_path
        self.confirm_fn = confirm_fn

    def check(self, tool: str, path: str, required: str, action: str = "") -> Path:
        """Return the safe absolute path, or raise PermissionDenied.

        `required` is the permission level the action needs.
        `action` is a short human description, shown when asking to confirm.
        """
        try:
            if not has_permission(self.permission, required):
                raise PermissionDenied(
                    f"needs '{required}' permission, agent has '{self.permission}'"
                )
            safe_path = resolve_in_sandbox(self.folder, path)
            if required == "modify":
                question = f"{tool}: {action or 'change'} {path}"
                if not self.confirm_fn(question):
                    raise PermissionDenied("the user said no")
        except PermissionDenied as error:
            self.log(tool, path, allowed=False, reason=str(error))
            raise
        self.log(tool, path, allowed=True)
        return safe_path

    def log(self, tool: str, path: str, allowed: bool, reason: str = "") -> None:
        write_log(self.log_path, tool, str(path), allowed, reason)
