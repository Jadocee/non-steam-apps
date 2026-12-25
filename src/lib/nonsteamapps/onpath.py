"""``nonsteamapps`` on the user's ``PATH``, so that Konsole runs it by its name.

The installer links ``~/.local/bin/nonsteamapps``, in the folder systemd names for a user's own programs
(``systemd-path user-binaries``), to the launcher. SteamOS puts that folder on no ``PATH``, and Konsole starts bash
without a login, so that it reads only ``~/.bashrc``; NonSteamApps therefore also adds a block of its own there,
which puts the folder on ``PATH`` where it is missing. Each is added once, as Konsole's pin is (see
:func:`desktop.pin_once`): taken away, it stays away until NonSteamApps is uninstalled and installed again. The
uninstall takes away only what is still NonSteamApps' own: the link while it points at the launcher, and the block
as it was written.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List

from .fsutil import atomic_write_bytes, atomic_write_json, read_json

NAME = "nonsteamapps"
BEGIN = "# >>> NonSteamApps: its command on PATH >>>"
END = "# <<< NonSteamApps <<<"
BLOCK = f"""{BEGIN}
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) PATH="$HOME/.local/bin:$PATH" ;;
esac
{END}
"""


def link_path(home: Path) -> Path:
    return Path(home) / ".local" / "bin" / NAME


def bashrc(home: Path) -> Path:
    """``~/.bashrc``, or the file it links to, as dotfile managers link it, which then gets the block."""
    return Path(os.path.realpath(Path(home) / ".bashrc"))


def _record(record: Path) -> Dict[str, bool]:
    return {key: bool(value) for key, value in read_json(record).items()}


def ours(link: Path, launcher: Path) -> bool:
    """Whether ``link`` is a link to ``launcher``."""
    try:
        return Path(link).is_symlink() and os.path.realpath(link) == os.path.realpath(launcher)
    except OSError:
        return False


def add_once(launcher: Path, home: Path, record: Path) -> List[str]:
    """Link the command and put its folder on ``PATH`` in ``~/.bashrc``, each unless done before; return what was done
    now, or found in the way, as ``link``, ``bashrc`` and ``taken``, for a ``~/.local/bin/nonsteamapps`` of someone else's."""
    done = _record(record)
    changed: List[str] = []
    if not done.get("link"):
        link = link_path(home)
        if not os.path.lexists(link):
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(launcher)
            changed.append("link")
            done["link"] = True
        elif ours(link, launcher):
            done["link"] = True
        else:
            changed.append("taken")
    if not done.get("bashrc"):
        path = bashrc(home)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except (OSError, UnicodeDecodeError):
            text = None
        if text is not None:
            if BEGIN not in text:
                atomic_write_bytes(path, (text + ("\n" if text and not text.endswith("\n") else "") + BLOCK).encode("utf-8"))
                changed.append("bashrc")
            done["bashrc"] = True
    atomic_write_json(record, done)
    return changed


def remove(launcher: Path, home: Path) -> List[str]:
    """Take away the link while it points at ``launcher``, and the block as :func:`add_once` wrote it; return what went."""
    removed: List[str] = []
    link = link_path(home)
    if ours(link, launcher):
        link.unlink()
        removed.append("link")
    path = bashrc(home)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return removed
    if BLOCK in text:
        atomic_write_bytes(path, text.replace(BLOCK, "", 1).encode("utf-8"))
        removed.append("bashrc")
    return removed
