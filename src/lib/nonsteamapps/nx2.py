"""NonSteamApps' own build of Eden-NX2, Eden with early support for Switch 2 games.

Eden-NX2's author publishes Windows builds only, so NonSteamApps builds Eden-NX2's official source, the
``eden-nx2`` branch of :data:`REPOSITORY`, on this machine. It builds with Flathub's KDE SDK, the one
Flathub builds Eden with, into a Flatpak of its own, :data:`APP_ID`: the build is exported to a repository
in NonSteamApps' folder and installed from there into the user installation, so that it runs as Eden from
Flathub does.

Everything the build runs comes from the SDK, in Flatpak's build sandbox: git fetches the source at one
commit, and Eden's build downloads the libraries it bundles, each checked against the SHA-512 recorded in
Eden's ``cpmfile.json``. Those downloads and the compiler's cache are kept for the next build, which
``nonsteamapps update`` starts when the branch has moved. The repository keeps the build that was installed
before, for :meth:`Builder.rollback`.
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from . import flatpak, net, ui
from .builds import BuildError
from .fsutil import atomic_write_bytes, atomic_write_json, read_json

APP_ID = "io.github.jadocee.nonsteamapps.EdenNX2"
NAME = "Eden-NX2"
REPOSITORY = "https://git.eden-emu.dev/Takoroka/eden-nx2.git"
BRANCH = "eden-nx2"
SDK = "org.kde.Sdk"
RUNTIME = "org.kde.Platform"
RUNTIME_VERSION = "6.11"
REMOTE = "nonsteamapps"
FLATPAK_BRANCH = "stable"
KEEP = 2
RECORD = "builds.json"
LOG = "build.log"
BUILD_SPACE = 2 << 30
SDK_SPACE = 4 << 30
JOB_MEMORY = 2 << 30
SANDBOX = "/run/nonsteamapps"
EDEN_ID = "dev.eden_emu.eden"
CPM_CACHE = ".cache/cpm"
CONFIGURE = (
    "-G", "Ninja",
    "-DCMAKE_BUILD_TYPE=Release",
    "-DCMAKE_INSTALL_PREFIX=/app",
    "-DCMAKE_C_COMPILER_LAUNCHER=ccache",
    "-DCMAKE_CXX_COMPILER_LAUNCHER=ccache",
    "-DBUILD_TESTING=OFF",
    "-DYUZU_TESTS=OFF",
    "-DENABLE_WERROR=OFF",
    "-DENABLE_QT_TRANSLATION=ON",
    "-DENABLE_UPDATE_CHECKER=OFF",
    "-DUSE_DISCORD_PRESENCE=OFF",
    "-DYUZU_CMD=OFF",
    "-DYUZU_ROOM_STANDALONE=OFF",
    "-DYUZU_USE_BUNDLED_QT=OFF",
    "-DYUZU_USE_QT_MULTIMEDIA=OFF",
    "-DYUZU_USE_QT_WEB_ENGINE=OFF",
    "-DYUZU_USE_BUNDLED_FFMPEG=OFF",
    "-DYUZU_USE_BUNDLED_SDL3=OFF",
    "-DYUZU_USE_BUNDLED_SIRIT=OFF",
    "-DYUZU_USE_BUNDLED_OPENSSL=OFF",
    "-DYUZU_DISABLE_LLVM=ON",
    "-DYUZU_STATIC_BUILD=OFF",
    "-DNIGHTLY_BUILD=OFF",
    "-DVulkanHeaders_FORCE_BUNDLED=ON",
)
FINISH = (
    "--command=eden",
    "--device=all",
    "--socket=wayland",
    "--socket=fallback-x11",
    "--socket=pulseaudio",
    "--share=network",
    "--share=ipc",
    "--env=QT_QPA_PLATFORM=xcb;wayland",
)
X86_64_V3 = ("avx2", "bmi1", "bmi2", "f16c", "fma", "abm", "movbe", "xsave")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_FLATPAK_COMMIT = re.compile(r"[0-9a-f]{64}\Z")
_PROGRESS = re.compile(r"\[(\d+)/(\d+)\]")


@dataclass(frozen=True)
class Build:
    """One build of Eden-NX2: the source ``commit`` it was built from, and ``flatpak``, the commit it became in the repository."""

    commit: str
    date: str = ""
    subject: str = ""
    flatpak: str = ""


def describe(build: Optional[Build]) -> str:
    """A build as people read it: its source commit and that commit's date."""
    if build is None:
        return "not built"
    if not build.commit:
        return "from a build NonSteamApps has no record of"
    return build.commit[:8] + (f" ({build.date[:10]})" if build.date else "")


def remote_refs(repository: str, fetch: Optional[Callable[[str], bytes]] = None) -> Dict[str, str]:
    """The branches and tags of a git ``repository``, as its server advertises them over HTTP."""
    data = (fetch or net.fetch_bytes)(f"{repository}/info/refs?service=git-upload-pack")
    refs: Dict[str, str] = {}
    position = 0
    while position + 4 <= len(data):
        try:
            length = int(data[position:position + 4], 16)
        except ValueError as exc:
            raise BuildError(f"{repository} did not answer as a git repository") from exc
        if length < 4:
            position += 4
            continue
        line = data[position + 4:position + length].split(b"\0", 1)[0].decode("utf-8", "replace").rstrip("\n")
        position += length
        commit, _, name = line.partition(" ")
        if _COMMIT.match(commit) and name:
            refs[name] = commit
    return refs


def jobs(cpus: Optional[int] = None, meminfo: Path = Path("/proc/meminfo")) -> int:
    """How many compilers to run at once: one for each processor, while each has about 2 GB of free memory."""
    cpus = cpus or os.cpu_count() or 1
    try:
        values = dict(line.split(":", 1) for line in Path(meminfo).read_text(encoding="utf-8").splitlines() if ":" in line)
        available = int(values["MemAvailable"].split()[0]) * 1024
    except (OSError, KeyError, ValueError, IndexError):
        return max(1, min(cpus, 4))
    return max(1, min(cpus, available // JOB_MEMORY))


def compiler_flags(cpuinfo: Path = Path("/proc/cpuinfo")) -> str:
    """Flags for the compiler: x86-64-v3, as Flathub builds Eden, on a processor that has it."""
    try:
        text = Path(cpuinfo).read_text(encoding="utf-8")
    except OSError:
        return "-pipe"
    found = next((set(line.split(":", 1)[1].split()) for line in text.splitlines() if line.startswith("flags")), set())
    return "-march=x86-64-v3 -mtune=generic -pipe" if all(flag in found for flag in X86_64_V3) else "-pipe"


def rename_exports(files: Path) -> List[Path]:
    """Give Eden's menu entry and icons the Flatpak's own name, which Flatpak exports, and drop what would claim Eden's file types.

    Eden from Flathub stays the program that opens Switch files; Eden-NX2's entry only starts it.
    """
    renamed: List[Path] = []
    for path in sorted((Path(files) / "share").rglob(f"{EDEN_ID}.*")):
        if path.parent.name == "metainfo" or path.parent.parent.name == "mime":
            path.unlink()
            continue
        target = path.with_name(APP_ID + path.name[len(EDEN_ID):])
        if path.suffix == ".desktop":
            text = re.sub(r"(?m)^(Name|Comment)\[[^\]]*\]=.*\n|^MimeType=.*\n", "", path.read_text(encoding="utf-8"))
            text = re.sub(r"(?m)^Name=.*$", f"Name={NAME}", text, count=1)
            text = re.sub(r"(?m)^Comment=.*$", "Comment=Eden with early support for Switch 2 games, built by NonSteamApps from its source", text, count=1)
            target.write_text(re.sub(r"(?m)^Icon=.*$", f"Icon={APP_ID}", text), encoding="utf-8")
            path.unlink()
        else:
            path.rename(target)
        renamed.append(target)
    return renamed


def _show_progress(line: str, shown: Tuple[int, int]) -> Tuple[int, int]:
    """Show each tenth of Ninja's steps done, and each step on the progress bar, from a line of its output.

    ``shown`` is the steps Ninja counts and the tenth last shown.
    """
    match = _PROGRESS.match(line)
    if not match:
        return shown
    done, total = int(match.group(1)), int(match.group(2))
    ui.advance(done / max(total, 1), f"{done} of {total} steps")
    last = shown[1] if total == shown[0] else 0
    step = done * 100 // max(total, 1) // 10 * 10
    if step > last:
        ui.info(f"  {NAME} is {step}% built ({done} of {total} steps)")
        return total, step
    return total, last


class Builder:
    """Eden-NX2's source, builds and caches under ``root``, and the Flatpak built from them."""

    label = NAME
    weekly = False
    updates_itself = False
    origin = "its source"
    describe = staticmethod(describe)

    def __init__(self, root: Path, command: str = "flatpak", repository: str = REPOSITORY) -> None:
        self.root = Path(root)
        self.command = command
        self.repository = repository

    @property
    def source(self) -> Path:
        return self.root / "source"

    @property
    def work(self) -> Path:
        return self.root / "build"

    @property
    def stage(self) -> Path:
        return self.root / "app"

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def cpm(self) -> Path:
        return self.root / "cpm"

    @property
    def ccache(self) -> Path:
        return self.root / "ccache"

    @property
    def log(self) -> Path:
        return self.root / LOG

    @property
    def record(self) -> Path:
        return self.root / RECORD

    def versions(self) -> List[Build]:
        """The builds the repository keeps, newest first."""
        names, builds = [field.name for field in fields(Build)], read_json(self.record).get("builds")
        return [Build(**{name: str(entry.get(name, "")) for name in names})
                for entry in (builds if isinstance(builds, list) else []) if isinstance(entry, dict)]

    def _save(self, builds: Sequence[Build]) -> None:
        atomic_write_json(self.record, {"builds": [asdict(build) for build in builds]})

    def installed_commit(self) -> str:
        """The repository commit of the installed Flatpak, or "" when it is not installed."""
        result = self._output("info", "--user", "--show-commit", APP_ID)
        return result if _FLATPAK_COMMIT.match(result) else ""

    def current(self) -> Optional[Build]:
        """The installed build, or ``None`` when Eden-NX2's Flatpak is not installed."""
        installed = self.installed_commit()
        if not installed:
            return None
        return next((build for build in self.versions() if build.flatpak == installed), Build(commit="", flatpak=installed))

    def latest(self) -> str:
        """The newest commit on the branch."""
        try:
            refs = remote_refs(self.repository)
        except OSError as exc:
            raise BuildError(f"could not reach {self.repository}: {ui.reason(exc)}") from exc
        commit = refs.get(f"refs/heads/{BRANCH}")
        if not commit:
            raise BuildError(f"{self.repository} has no branch {BRANCH}")
        return commit

    def update(self, asked: bool = True) -> Optional[Build]:
        """Install the branch's newest commit, built here unless the repository keeps it; return it, or ``None`` when it is installed.
        The weekly update, which nobody ``asked`` for, leaves the build alone."""
        latest = self.latest()
        current = self.current()
        if current and current.commit == latest:
            return None
        kept = next((build for build in self.versions() if build.commit == latest), None)
        if kept and self._deploy(kept):
            return kept
        return self.build(latest)

    def rollback(self) -> Build:
        """Install the build before the installed one, where the repository keeps it, and keep Flatpak from updating it."""
        builds, current = self.versions(), self.current()
        older = builds[builds.index(current) + 1:] if current in builds else builds if current else []
        if not older:
            raise BuildError(f"no older build of {NAME} is kept to switch back to")
        self._call("update", "--user", "--noninteractive", "-y", f"--commit={older[0].flatpak}", APP_ID)
        self._call("mask", "--user", APP_ID, check=False)
        return older[0]

    def present(self) -> bool:
        """Whether there is anything of Eden-NX2's to remove."""
        return self.root.exists()

    def remove(self) -> None:
        """Forget the repository and delete the source, builds and caches; the Flatpak itself is uninstalled as other apps are."""
        self._call("mask", "--user", "--remove", APP_ID, check=False, log=False)
        self._call("remote-delete", "--user", "--force", REMOTE, check=False, log=False)
        shutil.rmtree(self.root, ignore_errors=True)

    def build(self, commit: str) -> Build:
        """Fetch ``commit``, build it, export it to the repository and install it from there."""
        if not _COMMIT.match(commit):
            raise BuildError(f"{commit!r} is not a full git commit")
        self.root.mkdir(parents=True, exist_ok=True)
        with _locked(self.root / ".lock"):
            missing = [f"{ref}//{RUNTIME_VERSION}" for ref in (SDK, RUNTIME) if not self._has(f"{ref}//{RUNTIME_VERSION}")]
            needed = BUILD_SPACE + (SDK_SPACE if missing else 0)
            free = shutil.disk_usage(self.root).free
            if free < needed:
                raise BuildError(f"building {NAME} needs about {needed >> 30} GB free in {self.root}; there are {free / (1 << 30):.1f} GB")
            self.log.write_text("", encoding="utf-8")
            started = time.monotonic()
            try:
                self._prepare(missing)
                build = self._fetch(commit)
                count = jobs()
                ui.info(f"Building {NAME} {describe(build)} with {count} jobs at once; this can take an hour, and the log is {self.log}")
                ui.advance(0.0, "configuring the build")
                self._sdk("cmake", "-S", f"{SANDBOX}/source", "-B", f"{SANDBOX}/build", *CONFIGURE, network=True)
                self._sdk("cmake", "--build", f"{SANDBOX}/build", "--parallel", str(count), progress=True)
                ui.advance(1.0, "installing")
                self._sdk("cmake", "--install", f"{SANDBOX}/build")
                rename_exports(self.stage / "files")
                if not os.access(self.stage / "files" / "bin" / "eden", os.X_OK):
                    raise BuildError("the build installed no eden program")
                self._call("build-finish", str(self.stage), *FINISH)
                before, installed, ref = self.versions(), self.current(), self._ref()
                if installed in before and ref.is_file():
                    before = [installed]
                    atomic_write_bytes(ref, f"{installed.flatpak}\n".encode())
                subject = f"{NAME} {build.commit[:8]}" + (f": {build.subject}" if build.subject else "")
                self._call("build-export", f"--subject={subject}", str(self.repo), str(self.stage), FLATPAK_BRANCH)
                self._call("build-update-repo", "--prune", f"--prune-depth={KEEP - 1}", str(self.repo))
                built = Build(build.commit, build.date, build.subject, self._repo_commit())
                self._save([built, *[old for old in before if old.flatpak != built.flatpak]][:KEEP])
                if not self._deploy(built):
                    raise BuildError(f"{APP_ID} was exported to {self.repo} but not installed from it")
            except BuildError as exc:
                raise BuildError(f"{exc}{self._tail()}") from None
            finally:
                shutil.rmtree(self.stage, ignore_errors=True)
                shutil.rmtree(self.work, ignore_errors=True)
            minutes = round((time.monotonic() - started) / 60)
            ui.info(f"Built {NAME} {describe(built)} in {minutes} minute{'' if minutes == 1 else 's'}")
            return built

    def _deploy(self, build: Build) -> bool:
        """Install ``build`` from the repository, or switch the installed Flatpak to it; return whether it is the one installed."""
        if not build.flatpak or not self.repo.is_dir():
            return False
        self._call("remote-add", "--user", "--if-not-exists", "--no-gpg-verify", f"--title=NonSteamApps: {NAME} built here", REMOTE, str(self.repo))
        self._call("remote-modify", "--user", f"--url=file://{self.repo}", REMOTE)
        self._call("mask", "--user", "--remove", APP_ID, check=False)
        if self.installed_commit():
            self._call("update", "--user", "--noninteractive", "-y", f"--commit={build.flatpak}", APP_ID)
        else:
            self._call("install", "--user", "--noninteractive", "-y", REMOTE, APP_ID)
        return self.installed_commit() == build.flatpak

    def _ref(self) -> Path:
        """The file that names the repository's newest build, which the next export makes the build before its own."""
        return self.repo / "refs" / "heads" / "app" / APP_ID / self._output("--default-arch") / FLATPAK_BRANCH

    def _repo_commit(self) -> str:
        try:
            commit = self._ref().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise BuildError(f"the repository has no {APP_ID} after the export: {exc}") from exc
        if not _FLATPAK_COMMIT.match(commit):
            raise BuildError(f"the repository holds an unexpected commit for {APP_ID}: {commit!r}")
        return commit

    def _has(self, ref: str) -> bool:
        return subprocess.run([self.command, "info", ref], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False).returncode == 0

    def _prepare(self, missing: Sequence[str]) -> None:
        """Install the SDK and runtime that no installation has, then start a fresh build folder."""
        if missing:
            ui.info(f"Installing {' and '.join(missing)} from Flathub, which the build needs")
            self._call("remote-add", "--user", "--if-not-exists", flatpak.REMOTE, flatpak.REMOTE_URL)
            if ui.progressing():
                self._call("install", "--user", "-y", flatpak.REMOTE, *missing, follow="SDK")
            else:
                self._call("install", "--user", "--noninteractive", "-y", flatpak.REMOTE, *missing)
        shutil.rmtree(self.stage, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)
        for folder in (self.work, self.cpm, self.ccache):
            folder.mkdir(parents=True, exist_ok=True)
        self._call("build-init", str(self.stage), APP_ID, SDK, RUNTIME, RUNTIME_VERSION)

    def _fetch(self, commit: str) -> Build:
        """Fetch only ``commit``, with the SDK's git, into a fresh source folder."""
        shutil.rmtree(self.source, ignore_errors=True)
        (self.source / CPM_CACHE).mkdir(parents=True)
        ui.info(f"Fetching {NAME}'s source at {commit[:8]} from {self.repository}")
        ui.advance(0.0, "fetching its source")
        git = ("git", "-C", f"{SANDBOX}/source")
        self._sdk(*git, "init", "-q")
        self._sdk(*git, "fetch", "-q", "--depth", "1", self.repository, commit, network=True)
        self._sdk(*git, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD")
        found, date, subject = (self._sdk(*git, "log", "-1", "--format=%H%x00%cI%x00%s", capture=True).strip().split("\0") + ["", ""])[:3]
        if found != commit:
            raise BuildError(f"git checked out {found[:12] or 'nothing'} instead of {commit[:12]}")
        return Build(commit, date, subject)

    def _sandbox(self, network: bool) -> List[str]:
        flags = compiler_flags()
        options = [
            "--die-with-parent",
            f"--bind-mount={SANDBOX}/source={self.source}",
            f"--bind-mount={SANDBOX}/source/{CPM_CACHE}={self.cpm}",
            f"--bind-mount={SANDBOX}/build={self.work}",
            f"--bind-mount={SANDBOX}/ccache={self.ccache}",
            f"--build-dir={SANDBOX}/build",
            f"--env=CCACHE_DIR={SANDBOX}/ccache",
            "--env=CCACHE_MAXSIZE=1G",
            f"--env=CFLAGS={flags}",
            f"--env=CXXFLAGS={flags}",
        ]
        return options + (["--share=network"] if network else [])

    def _sdk(self, *command: str, network: bool = False, progress: bool = False, capture: bool = False) -> str:
        """Run ``command`` in the build sandbox, with the SDK, logging its output; return the output when ``capture``."""
        return self._logged([self.command, "build", *self._sandbox(network), str(self.stage), *command], " ".join(command[:2]),
                            progress=progress, capture=capture)

    def _call(self, *arguments: str, check: bool = True, log: bool = True, follow: str = "") -> None:
        self._logged([self.command, *arguments], f"flatpak {arguments[0]}", check=check, log=log, follow=follow)

    def _output(self, *arguments: str) -> str:
        try:
            result = subprocess.run([self.command, *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        except OSError:
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    def _logged(self, arguments: List[str], label: str, check: bool = True, progress: bool = False, capture: bool = False,
                log: bool = True, follow: str = "") -> str:
        """Run ``arguments`` with their output in the log; return it when ``capture``.

        With ``progress``, Ninja's steps are shown (see :func:`_show_progress`). With ``follow``, the progress of a
        Flatpak install goes to the progress bar as ``follow``'s instead of the log (see :class:`flatpak.Progress`).
        """
        output = open(self.log, "a", encoding="utf-8") if log else open(os.devnull, "w", encoding="utf-8")
        with output:
            output.write("$ " + " ".join(arguments) + "\n")
            output.flush()
            try:
                process = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           text=True, errors="replace")
            except OSError as exc:
                raise BuildError(f"could not run {arguments[0]}: {exc}") from exc
            captured: List[str] = []
            shown = (0, 0)
            reader = flatpak.Progress() if follow else None
            with process:
                for line in process.stdout:
                    found = reader.read(line) if reader else None
                    if found:
                        ui.advance(0.0, f"{follow}: {found[1]}")
                        continue
                    output.write(line)
                    if capture:
                        captured.append(line)
                    if progress:
                        shown = _show_progress(line, shown)
                status = process.wait()
        if status != 0 and check:
            raise BuildError(f"{label} failed with exit status {status}")
        return "".join(captured)

    def _tail(self) -> str:
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return f"\nThe end of {self.log}:\n" + "\n".join(f"  {line}" for line in text[-20:])


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One build at a time: an exclusive lock on a file, given up when the build ends."""
    with open(path, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BuildError(f"another build of {NAME} is running") from None
        yield
