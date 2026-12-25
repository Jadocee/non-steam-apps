"""NonSteamApps' own copy of Helium, the browser its web apps run in.

Helium publishes no Flatpak, so NonSteamApps installs its release archive (see :mod:`builds`), after checking the
archive's signature against Helium's bundled public key.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from . import builds, device, net, ui
from .builds import Build, BuildError
from .fsutil import atomic_write_bytes

FINGERPRINT = "BE677C1989D35EAB2C5F26C9351601AD01D6378E"
WRAPPER = "helium-wrapper"
LEFT = ".rolled-back-from"


class Runtime(builds.Builds):
    """Helium versions installed under ``root``, checked against the public key in ``key``."""

    label = "Helium"
    repo = "imputnet/helium-linux"
    programs = ("helium", WRAPPER)
    running = ("helium",)
    archive = re.compile(r"helium-(\d+(?:\.\d+){1,4})-")
    weekly = True

    def __init__(self, root: Path, key: Path, fingerprint: str = FINGERPRINT) -> None:
        super().__init__(root)
        self.key = Path(key)
        self.fingerprint = fingerprint
        self.checked = f"by its signature (key {fingerprint[:4]} … {fingerprint[-4:]})"

    @property
    def widevine(self) -> Path:
        """Widevine, which Helium downloads on first use, shared by every profile."""
        return self.root / "WidevineCdm"

    @property
    def executable(self) -> Path:
        return self.root / "current" / WRAPPER

    def valid(self, tag: str) -> bool:
        return bool(re.fullmatch(r"\d+(\.\d+){1,4}", tag))

    def order(self, tag: str) -> Tuple[int, ...]:
        return tuple(int(part) for part in tag.split("."))

    def asset(self, tag: str) -> str:
        processor = device.current().processor
        return f"helium-{tag}-{'arm64' if processor == device.ARM64 else processor}_linux.tar.xz"

    def build(self, tag: str) -> Build:
        return Build(tag, f"https://github.com/{self.repo}/releases/download/{tag}/{self.asset(tag)}")

    def latest(self) -> Build:
        """The newest release, from GitHub's API or, failing that, its latest-release redirect."""
        tag = str((self.marked_latest() or {}).get("tag_name"))
        if not self.valid(tag):
            try:
                tag = net.final_url(f"https://github.com/{self.repo}/releases/latest").rstrip("/").rsplit("/", 1)[-1]
            except OSError as exc:
                raise BuildError(f"GitHub could not be asked for Helium's latest release: {ui.reason(exc)}") from exc
        if not self.valid(tag):
            raise BuildError("GitHub names no latest release of Helium")
        return self.build(tag)

    def install(self, archive: Optional[Path] = None, verify: bool = True, build: Optional[Build] = None) -> str:
        """Install the newest release, ``build``, or ``archive``, with its ``.asc`` signature beside it; return its version."""
        version = super().install(archive, verify, build)
        (self.root / LEFT).unlink(missing_ok=True)
        return version

    def left(self) -> str:
        """The version a rollback switched away from, until a version is installed again, or ``""``."""
        try:
            return (self.root / LEFT).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def update(self, asked: bool = True) -> Optional[str]:
        """Install a newer release if there is one; return its version. The weekly update, which nobody ``asked`` for, leaves out
        the version a rollback switched away from."""
        build, current = self.latest(), self.current()
        if current and self.order(build.tag) <= self.order(current) or not asked and build.tag == self.left():
            return None
        return self.install(build=build)

    def rollback(self) -> str:
        """Switch to the version before the active one, on which the weekly update leaves it until there is a newer one than the one left."""
        left = self.current()
        version = super().rollback()
        if left:
            atomic_write_bytes(self.root / LEFT, f"{left}\n".encode())
        return version

    def download(self, build: Build) -> Path:
        self.downloads.mkdir(parents=True, exist_ok=True)
        signature = f"{self.asset(build.tag)}.asc"
        try:
            net.download(f"{build.url}.asc", self.downloads / signature)
        except OSError as exc:
            raise BuildError(f"could not download {signature}: {ui.reason(exc)}") from exc
        return super().download(build)

    def flaw(self, archive: Path, build: Build) -> str:
        """What keeps ``archive`` from being taken for Helium's own: it must carry a valid signature by Helium's key."""
        signature = Path(f"{archive}.asc")
        if not signature.is_file():
            return f"its signature, {signature.name}, is not beside it"
        if not (shutil.which("gpg") and shutil.which("gpgv")):
            return "gpg and gpgv, which check its signature, are not installed"
        with tempfile.TemporaryDirectory() as home:
            keyring = Path(home) / "helium.gpg"
            dearmored = subprocess.run(
                ["gpg", "--batch", "--quiet", "--homedir", home, "--dearmor", "--output", str(keyring), str(self.key)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            if dearmored.returncode != 0:
                return f"gpg could not read Helium's key, {self.key}: {dearmored.stderr.strip()}"
            status = subprocess.run(
                ["gpgv", "--homedir", home, "--status-fd", "1", "--keyring", str(keyring), str(signature), str(archive)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            ).stdout
        for line in status.splitlines():
            if line.startswith("[GNUPG:] VALIDSIG ") and self.fingerprint in line.split()[2:]:
                return ""
        return "it is not signed with Helium's key, so it may not be Helium's own"
