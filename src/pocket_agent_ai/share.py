"""`pocket-agent export` / `import`: move an agent to another computer.

An export is a normal .zip file with the agent's own data folder in it:

    agent.yaml      settings
    db/             the search index (ChromaDB), so nothing is re-embedded
    index.json      which files were indexed
    keywords.json   saved keyword index (if present)

It does NOT contain your original files or actions.log. Note that the
search index stores the text of every passage, so treat an export as being
as private as the documents themselves.

On import, the zip is checked carefully before anything is written:
only the files above are accepted, and no path may point outside the new
agent's folder ("zip slip"), so a bad zip can't overwrite other files.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import yaml

from . import config as cfg

# Top-level names an export may contain. Anything else is refused on import.
ALLOWED_TOP_LEVEL = {"agent.yaml", "db", "index.json", "keywords.json"}
MAX_IMPORT_BYTES = 20 * 1024**3  # 20 GB unpacked: refuse anything bigger (zip bomb)


def export_agent(config: cfg.AgentConfig, destination: Path) -> int:
    """Write the agent's data to a zip file. Returns the number of files stored."""
    destination = Path(destination)
    count = 0
    # Write to a temporary name first, so a failed export never leaves half a file.
    partial = destination.with_name(destination.name + ".partial")
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(config.home.rglob("*")):
                relative = path.relative_to(config.home)
                if relative.parts[0] not in ALLOWED_TOP_LEVEL:
                    continue  # e.g. actions.log stays on this computer
                if path.is_symlink() or not path.is_file():
                    continue
                archive.write(path, relative.as_posix())
                count += 1
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return count


def check_member(name: str) -> PurePosixPath:
    """Refuse zip entries that could escape the agent folder or aren't ours."""
    path = PurePosixPath(name)
    if (
        not name
        or "\\" in name  # Windows-style separators could sneak a ".." past us
        or path.is_absolute()
        or ":" in path.parts[0]  # "C:..." drive names
        or any(part in ("..", "") for part in path.parts)
    ):
        raise ValueError(f"Unsafe path in the zip: {name!r}")
    if path.parts[0] not in ALLOWED_TOP_LEVEL:
        raise ValueError(f"Unexpected file in the zip: {name!r} (is this a pocket-agent export?)")
    return path


def import_agent(
    zip_path: Path, folder: str | None = None, name: str | None = None
) -> cfg.AgentConfig:
    """Create a new agent from an export. Returns its settings.

    folder: where the documents are on this computer (default: the folder
            stored in the export, if it exists here).
    name:   the new agent's name (default: the name stored in the export).
    """
    zip_path = Path(zip_path)
    if not zipfile.is_zipfile(zip_path):
        raise ValueError(f"{zip_path} is not a zip file.")

    with zipfile.ZipFile(zip_path) as archive:
        members = archive.infolist()
        # 1. Check every entry before writing anything.
        total = 0
        for info in members:
            check_member(info.filename)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"Links are not allowed in the zip: {info.filename!r}")
            total += info.file_size
        if total > MAX_IMPORT_BYTES:
            raise ValueError("The zip is too large to import.")
        if "agent.yaml" not in {info.filename for info in members}:
            raise ValueError("The zip has no agent.yaml (is this a pocket-agent export?)")

        # 2. Unpack into a temporary folder next to the agents.
        cfg.agents_dir().mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".import-", dir=cfg.agents_dir()))
        try:
            for info in members:
                if info.is_dir():
                    continue
                target = staging.joinpath(*PurePosixPath(info.filename).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
            return _install(staging, folder, name)
        finally:
            # Only ever removes our own temporary folder inside the agents folder.
            shutil.rmtree(staging, ignore_errors=True)


def _install(staging: Path, folder: str | None, name: str | None) -> cfg.AgentConfig:
    """Fix up the unpacked settings and move them into place."""
    from .wizard import check_folder  # same folder rules as `pocket-agent new`

    data = yaml.safe_load((staging / "agent.yaml").read_text(encoding="utf-8")) or {}
    config = cfg.config_from_dict(data)

    config.name = name or config.name
    if not cfg.is_valid_name(config.name):
        raise ValueError(f"Invalid agent name {config.name!r}.")
    if cfg.agent_dir(config.name).exists():
        raise ValueError(
            f"An agent called {config.name!r} already exists. Choose another with --name."
        )

    chosen, problem = check_folder(folder or config.folder)
    if chosen is None:
        if folder is None:
            problem += " Tell me where the documents are with --folder."
        raise ValueError(problem)
    config.folder = str(chosen)
    config.validate()

    staging.rename(cfg.agent_dir(config.name))
    cfg.save_config(config)  # rewrite agent.yaml with the new name and folder
    return config
