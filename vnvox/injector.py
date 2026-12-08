"""1-click installer & clean uninstaller for the non-destructive Ren'Py bridge (`99_vnvox_bridge.rpy`)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vnvox.config import DEFAULT_SERVER_HOST, DEFAULT_SERVER_PORT, PROJECT_ROOT

BRIDGE_FILENAME = "99_vnvox_bridge.rpy"
BRIDGE_MANAGED_MARKER = "# VN-VOX-BRIDGE-MANAGED"
DEFAULT_BRIDGE_TEMPLATE = PROJECT_ROOT / "renpy_bridge" / BRIDGE_FILENAME

# Compiled bytecode files that Ren'Py may generate next to 99_vnvox_bridge.rpy
_COMPILED_ARTIFACTS = (
    "99_vnvox_bridge.rpyc",
    "99_vnvox_bridge.rpyb",
    "99_vnvox_bridge.rpyc.bak",
)


class InjectorError(RuntimeError):
    """Raised when a target folder is not a valid Ren'Py game directory or cannot be modified."""


@dataclass(frozen=True, slots=True)
class BridgeStatus:
    """Installation status of `99_vnvox_bridge.rpy` inside a Ren'Py game."""

    game_root: Path
    game_dir: Path
    target_file: Path
    installed: bool
    managed_by_vnvox: bool
    sync_translate: bool
    server_url: str
    removed_files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "game_root": str(self.game_root),
            "game_dir": str(self.game_dir),
            "game_name": self.game_root.name,
            "target_file": str(self.target_file),
            "installed": self.installed,
            "managed_by_vnvox": self.managed_by_vnvox,
            "sync_translate": self.sync_translate,
            "server_url": self.server_url,
            "removed_files": list(self.removed_files),
        }


def resolve_renpy_game_dir(user_path: str | Path) -> tuple[Path, Path]:
    """Resolve `(game_root, game_dir)` from either `<game_root>` or `<game_root>/game`.

    Raises `InjectorError` if the path does not exist or does not look like a Ren'Py game folder.
    """
    raw = str(user_path or "").strip().strip('"').strip("'")
    if not raw:
        raise InjectorError("Game directory path must not be empty.")

    path = Path(raw).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise InjectorError(f"Directory does not exist: {path}")

    # Case 1: User selected `<game_root>` containing a `game/` subdirectory
    candidate_sub = path / "game"
    if candidate_sub.is_dir():
        return path, candidate_sub

    # Case 2: User directly selected the `game/` subdirectory
    if path.name.lower() == "game":
        return path.parent, path

    # Case 3: Folder contains Ren'Py script/archive files directly
    renpy_markers = (".rpy", ".rpyc", ".rpa")
    if any(child.is_file() and child.suffix.lower() in renpy_markers for child in path.iterdir()):
        return path.parent if path.name.lower() == "game" else path, path

    raise InjectorError(
        f"'{path}' does not contain a Ren'Py 'game/' folder or .rpy/.rpyc/.rpa files."
    )


def render_bridge_script(
    *,
    server_url: str = f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}",
    sync_translate: bool = False,
    template_path: Path | None = None,
) -> str:
    """Render `99_vnvox_bridge.rpy` with configured local server URL and sync translation toggle."""
    tpl_path = template_path or DEFAULT_BRIDGE_TEMPLATE
    if not tpl_path.exists():
        raise InjectorError(f"Bridge template missing at {tpl_path}")

    base = server_url.strip().rstrip("/")
    content = tpl_path.read_text(encoding="utf-8")
    content = re.sub(
        r'^(\s*_VNVOX_URL\s*=\s*)"[^"]*"',
        rf'\1"{base}/api/hook"',
        content,
        flags=re.MULTILINE,
    )
    content = re.sub(
        r'^(\s*_VNVOX_SYNC_URL\s*=\s*)"[^"]*"',
        rf'\1"{base}/api/translate_sync"',
        content,
        flags=re.MULTILINE,
    )
    sync_literal = "True" if sync_translate else "False"
    content = re.sub(
        r"^(\s*_VNVOX_SYNC_TRANSLATE\s*=\s*)(True|False)",
        rf"\1{sync_literal}",
        content,
        flags=re.MULTILINE,
    )
    return content


def _inspect_bridge_file(target_file: Path) -> tuple[bool, bool, bool, str]:
    if not target_file.exists():
        return False, False, False, f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}"
    text = target_file.read_text(encoding="utf-8", errors="ignore")
    managed = BRIDGE_MANAGED_MARKER in text
    sync_match = re.search(r"^\s*_VNVOX_SYNC_TRANSLATE\s*=\s*(True|False)", text, flags=re.MULTILINE)
    sync_enabled = bool(sync_match and sync_match.group(1) == "True")
    url_match = re.search(r'^\s*_VNVOX_URL\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    server_url = f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}"
    if url_match:
        server_url = re.sub(r"/api/hook$", "", url_match.group(1))
    return True, managed, sync_enabled, server_url


def get_bridge_status(game_path: str | Path) -> BridgeStatus:
    """Inspect whether `99_vnvox_bridge.rpy` is installed in the given Ren'Py game."""
    game_root, game_dir = resolve_renpy_game_dir(game_path)
    target_file = game_dir / BRIDGE_FILENAME
    installed, managed, sync_enabled, server_url = _inspect_bridge_file(target_file)
    return BridgeStatus(
        game_root=game_root,
        game_dir=game_dir,
        target_file=target_file,
        installed=installed,
        managed_by_vnvox=managed,
        sync_translate=sync_enabled,
        server_url=server_url,
    )


def install_bridge(
    game_path: str | Path,
    *,
    server_url: str = f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}",
    sync_translate: bool = False,
    force: bool = False,
    template_path: Path | None = None,
) -> BridgeStatus:
    """Install (or update) `99_vnvox_bridge.rpy` non-destructively into `<game_dir>/game/`."""
    game_root, game_dir = resolve_renpy_game_dir(game_path)
    target_file = game_dir / BRIDGE_FILENAME

    if target_file.exists() and not force:
        existing_text = target_file.read_text(encoding="utf-8", errors="ignore")
        if BRIDGE_MANAGED_MARKER not in existing_text:
            raise InjectorError(
                f"Existing '{target_file}' was not created by VN-Vox. Pass force=True to overwrite."
            )

    rendered = render_bridge_script(
        server_url=server_url,
        sync_translate=sync_translate,
        template_path=template_path,
    )
    target_file.write_text(rendered, encoding="utf-8", newline="\n")

    # Remove stale compiled .rpyc so Ren'Py recompiles the fresh settings on next launch
    for artifact in _COMPILED_ARTIFACTS:
        art_path = game_dir / artifact
        if art_path.exists():
            try:
                art_path.unlink()
            except OSError:
                pass

    return get_bridge_status(game_root)


def uninstall_bridge(game_path: str | Path, *, force: bool = False) -> BridgeStatus:
    """Cleanly remove `99_vnvox_bridge.rpy` and any Ren'Py compiled `.rpyc` artifacts without traces."""
    game_root, game_dir = resolve_renpy_game_dir(game_path)
    target_file = game_dir / BRIDGE_FILENAME
    removed: list[str] = []

    if target_file.exists():
        if not force:
            existing_text = target_file.read_text(encoding="utf-8", errors="ignore")
            if BRIDGE_MANAGED_MARKER not in existing_text:
                raise InjectorError(
                    f"Refusing to delete unmanaged '{target_file}'. Pass force=True to override."
                )
        target_file.unlink()
        removed.append(target_file.name)

    for artifact in _COMPILED_ARTIFACTS:
        art_path = game_dir / artifact
        if art_path.exists():
            art_path.unlink()
            removed.append(art_path.name)

    return BridgeStatus(
        game_root=game_root,
        game_dir=game_dir,
        target_file=target_file,
        installed=False,
        managed_by_vnvox=False,
        sync_translate=False,
        server_url=f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}",
        removed_files=tuple(removed),
    )
