"""Builds that NonSteamApps downloads itself from a project's GitHub releases, as it does for Helium, KytyPS5 and Lichii.

None of them publishes a Flatpak. KytyPS5 and Lichii do not sign their builds either, so a download is installed only
once its size and SHA-256 match what GitHub's API records for the file; Helium's signature is checked instead. Each
build is kept in a folder named after its release's tag, ``current`` points at the active one, and the one that was
active before it stays, for :meth:`Builds.rollback`. A subclass says which releases and files are the project's builds
and how a build is laid out once installed.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from . import device, net, ui

KEEP = 2
BUILD_RECORD = ".nonsteamapps.json"
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")


@dataclass(frozen=True)
class Build:
    """A release's build for this machine, as GitHub's API describes it, or as far as it is known without it."""

    tag: str
    url: str = ""
    size: int = 0
    sha256: str = ""


class BuildError(RuntimeError):
    """A build could not be found, downloaded, checked or installed."""


def sha256(path: Path) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Builds:
    """A project's builds installed under ``root``, from its repository ``repo`` on GitHub, or on another forge at ``site``.

    ``api`` is the forge's API, ``host`` its name in messages, and ``origin`` what they call the project's releases there.

    ``label`` names the project in messages. A complete build holds the executable ``programs``; ``running`` are the
    files a process started from the build can be running, which :meth:`prune` keeps the build for. ``archive`` finds
    the tag in the name of a downloaded file, and ``prereleases`` count only where it is set. ``icon`` is the path of
    the app's icon in the project's repository, and ``library`` pairs Steam's artwork slots with the artwork the
    project publishes for them there. ``weekly`` says whether the weekly update brings the newest build too,
    and ``updates_itself`` that the program does so by itself once installed.
    """

    label = repo = icon = ""
    site = "https://github.com"
    api = "https://api.github.com"
    host = "GitHub"
    origin = "its GitHub releases"
    programs: Tuple[str, ...] = ()
    running: Tuple[str, ...] = ()
    archive: re.Pattern
    prereleases = False
    library: Tuple[Tuple[str, str], ...] = ()
    weekly = False
    updates_itself = False
    checked = "against the SHA-256 GitHub records for it"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def valid(self, tag: str) -> bool:
        """Whether ``tag`` is how the project tags a release with a build."""
        raise NotImplementedError

    def describe(self, tag: str) -> str:
        """A build's tag as people read it."""
        return tag

    def order(self, tag: str) -> Tuple:
        """How a build sorts among others installed at the same time, as far as is known; the newest sorts last."""
        return (tag,)

    def newest(self, releases: Sequence[object]) -> Build:
        """The newest of ``releases`` (GitHub's list, newest first) with a build, which must carry a SHA-256."""
        for release in releases:
            if not isinstance(release, dict) or release.get("draft") or (release.get("prerelease") and not self.prereleases):
                continue
            tag = str(release.get("tag_name") or "")
            name = self.asset(tag)
            asset = next((item for item in release.get("assets") or [] if isinstance(item, dict) and item.get("name") == name), None)
            if asset is None or not self.released(tag):
                continue
            url = str(asset.get("browser_download_url") or "")
            if not url.startswith(f"{self.site}/{self.repo}/releases/download/"):
                raise BuildError(f"{name} is not among {self.repo}'s own releases, so it was not installed")
            digest = self.digest(asset)
            size = asset.get("size")
            if digest is None or not isinstance(size, int) or size <= 0:
                raise BuildError(f"{self.host} records no {'SHA-256' if digest is None else 'size'} for {name}, so it was not installed")
            return Build(tag, url, size, digest)
        raise BuildError(f"none of {self.repo}'s recent releases has a build for this {device.current().name}")

    def digest(self, asset: dict) -> Optional[str]:
        """The SHA-256 the project's host records for the file ``asset``, or ``None`` where it records none."""
        match = _DIGEST.match(str(asset.get("digest") or ""))
        return match[1] if match else None

    def asset(self, tag: str) -> str:
        """The name of the file that holds release ``tag``'s build."""
        raise NotImplementedError

    def archive_build(self, archive: Path, verify: bool) -> Build:
        """The build a downloaded file is: its release, as :meth:`build` finds it, or unchecked only what the file itself says."""
        match = self.archive.match(archive.name)
        if not match:
            raise BuildError(f"{archive.name} is not named like a {self.label} Linux build")
        return self.build(match[1]) if verify else Build(match[1])

    def place(self, archive: Path, folder: Path) -> None:
        """Lay the build in ``archive`` out in the empty ``folder``.

        Python's ``data`` filter refuses links out of the folder and anything but files, folders and links. Reading the
        archive to its end checks its own checksum, which matters for one installed unchecked.
        """
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
            while tar.fileobj.read(1 << 20):
                pass

    def released(self, tag: str) -> bool:
        """Whether ``tag`` names one of the project's releases, rather than a build installed from a file unchecked."""
        return self.valid(tag)

    def urls(self) -> Dict[str, str]:
        """Where the project keeps the artwork ``library`` lists, by slot, and its app's icon, at the active build's release."""
        tag = self.current()
        files = (("icon", self.icon), *self.library) if tag and self.released(tag) else ()
        return {slot: f"https://raw.githubusercontent.com/{self.repo}/{tag}/{file}" for slot, file in files}

    @property
    def downloads(self) -> Path:
        return self.root / ".downloads"

    def folder(self, tag: str) -> Path:
        """The folder that holds release ``tag``'s build once installed."""
        return self.root / tag

    def _complete(self, tag: str) -> bool:
        return self.valid(tag) and all(os.access(self.root / tag / name, os.X_OK) for name in self.programs)

    def current(self) -> Optional[str]:
        try:
            target = os.readlink(self.root / "current")
        except OSError:
            return None
        return target if self._complete(target) else None

    def versions(self) -> List[str]:
        """Installed builds, the last installed first."""
        if not self.root.is_dir():
            return []
        found = [path.name for path in self.root.iterdir() if self._complete(path.name)]
        return sorted(found, key=lambda tag: (self._installed(tag), *self.order(tag)), reverse=True)

    def _installed(self, tag: str) -> float:
        """When the build was last installed, or 0 where nothing tells: NonSteamApps 3.4 kept no record of Helium's."""
        try:
            return (self.root / tag / BUILD_RECORD).stat().st_mtime
        except OSError:
            return 0.0

    def releases(self) -> List[object]:
        try:
            data = json.loads(net.fetch_text(f"{self.api}/repos/{self.repo}/releases?per_page=30", "application/vnd.github+json"))
        except (OSError, ValueError) as exc:
            raise BuildError(f"could not read {self.label}'s releases from {self.host}: {ui.reason(exc)}") from exc
        if not isinstance(data, list):
            raise BuildError(f"{self.host}'s answer about {self.label}'s releases was not a list")
        return data

    def marked_latest(self) -> Optional[dict]:
        """The release the project marks Latest on GitHub, or ``None`` where it marks none or GitHub cannot be asked."""
        try:
            data = json.loads(net.fetch_text(f"{self.api}/repos/{self.repo}/releases/latest", "application/vnd.github+json"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("tag_name") else None

    def latest(self) -> Build:
        """The build of the release the project marks Latest, where it has one for this machine, or else the newest in its
        list of releases. GitHub lists releases by when each was begun, so a project's Latest, finished later, can come
        below releases it did not mean to be installed, as KytyPS5's did."""
        marked = self.marked_latest()
        if marked is not None:
            try:
                return self.newest([marked])
            except BuildError:
                pass
        return self.newest(self.releases())

    def build(self, tag: str) -> Build:
        """The release ``tag``'s build, as GitHub records it."""
        for release in self.releases():
            if isinstance(release, dict) and release.get("tag_name") == tag:
                return self.newest([release])
        raise BuildError(f"{tag} is not among {self.label}'s recent releases on {self.host}")

    def download(self, build: Build) -> Path:
        self.downloads.mkdir(parents=True, exist_ok=True)
        archive = self.downloads / self.asset(build.tag)
        ui.info(f"Downloading {archive.name}" + (f" ({build.size / 1048576:.0f} MB)" if build.size else ""))
        try:
            net.download(build.url, archive, ui.downloaded)
        except OSError as exc:
            raise BuildError(f"could not download {archive.name}: {ui.reason(exc)}") from exc
        return archive

    def flaw(self, archive: Path, build: Build) -> str:
        """What keeps ``archive`` from being taken for the project's own ``build``, or ``""`` where nothing does."""
        if archive.stat().st_size == build.size and sha256(archive) == build.sha256:
            return ""
        return "the download does not have the size and SHA-256 GitHub records for it"

    def unpack(self, archive: Path, build: Build) -> None:
        if self._complete(build.tag):
            return
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".unpack.", dir=str(self.root)))
        try:
            self.place(archive, staging)
            found = list(staging.iterdir())
            tree = found[0] if len(found) == 1 and found[0].is_dir() else staging
            if not all(os.access(tree / name, os.X_OK) and not (tree / name).is_symlink() for name in self.programs):
                raise BuildError(f"unexpected {self.label} archive layout in {archive.name}")
            record = {"tag": build.tag, "sha256": build.sha256}
            (tree / BUILD_RECORD).write_text(json.dumps(record), encoding="utf-8")
            self.adopt(tree, build)
        except BuildError:
            raise
        except Exception as exc:
            raise BuildError(f"could not unpack {archive.name}: {ui.reason(exc)}") from exc
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def adopt(self, tree: Path, build: Build) -> None:
        """Put the unpacked ``tree`` where ``build`` belongs."""
        target = self.folder(build.tag)
        if target.exists():
            shutil.rmtree(target)
        tree.rename(target)

    def activate(self, tag: str) -> None:
        link = self.root / ".current.new"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(tag)
        os.replace(link, self.root / "current")

    def in_use(self, tag: str) -> bool:
        """Whether a running process was started from one of the build's ``running`` files, through any of its links."""
        programs = set()
        for name in self.running:
            try:
                found = os.stat(self.root / tag / name)
            except OSError:
                continue
            programs.add((found.st_dev, found.st_ino))
        for exe in Path("/proc").glob("[0-9]*/exe"):
            try:
                found = os.stat(exe)
            except OSError:
                continue
            if (found.st_dev, found.st_ino) in programs:
                return True
        return False

    def prune(self, before: Optional[str] = None) -> None:
        """Delete all but the active build and the one ``before`` it, or else the last installed other one, unless still running."""
        versions = self.versions()
        keep = [tag for tag in dict.fromkeys((self.current(), before, *versions)) if tag in versions][:KEEP]
        for tag in versions:
            if tag not in keep and not self.in_use(tag):
                shutil.rmtree(self.root / tag)

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Let one install at a time change ``root``, after any that runs already, and delete what an interrupted one left there."""
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / ".lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                ui.info(f"Waiting for another install of {self.label} to finish")
                fcntl.flock(lock, fcntl.LOCK_EX)
            for left in (self.downloads, *self.root.glob(".unpack.*")):
                shutil.rmtree(left, ignore_errors=True)
            yield

    def install(self, archive: Optional[Path] = None, verify: bool = True, build: Optional[Build] = None) -> str:
        """Install the newest build, ``build``, or the build in ``archive``; return its tag."""
        if archive is not None:
            archive = Path(archive).resolve()
            build = self.archive_build(archive, verify)
        build = build or self.latest()
        name = f"{self.label} {self.describe(build.tag)}"
        with self._alone():
            if archive or not self._complete(build.tag):
                try:
                    archive = archive or self.download(build)
                    if verify:
                        flaw = self.flaw(archive, build)
                        if flaw:
                            raise BuildError(f"{name} failed its check: {flaw}")
                        ui.ok(f"Checked {name} {self.checked}")
                    else:
                        ui.warn(f"Installing {name} without checking that it is the project's own (--skip-verify)")
                    self.unpack(archive, build)
                finally:
                    shutil.rmtree(self.downloads, ignore_errors=True)
            (self.folder(build.tag) / BUILD_RECORD).touch()
            before = self.current()
            self.activate(build.tag)
            self.prune(before)
        return build.tag

    def update(self, asked: bool = True) -> Optional[str]:
        """Install and switch to the newest build, unless it is already the active one; return its tag. The weekly update is not ``asked`` for."""
        build = self.latest()
        if self.current() == build.tag:
            return None
        return self.install(build=build)

    def rollback(self) -> str:
        """Switch to the build before the active one."""
        versions, current = self.versions(), self.current()
        older = versions[versions.index(current) + 1:] if current else versions
        if not older:
            raise BuildError(f"no older build of {self.label} is kept to switch back to")
        self.activate(older[0])
        return older[0]

    def present(self) -> bool:
        """Whether there is anything of the project's to remove."""
        return self.root.exists()

    def remove(self) -> None:
        if self.root.is_dir():
            shutil.rmtree(self.root)
