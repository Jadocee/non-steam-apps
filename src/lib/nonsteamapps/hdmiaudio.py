"""What the TV, soundbar or receiver on HDMI can play, and the sound output set up to send it what it plays.

Over HDMI, the device the Steam Machine is plugged into reports the sound it plays in its EDID, which Linux shows as
the ELD of each HDMI output, in ``/proc/asound/card<N>/eld#<codec>.<pin>``: whether a monitor is there, its name, and a
short audio descriptor for each format, with its coding type and channels (see :func:`parse_eld`). A soundbar or
receiver between the Steam Machine and the TV reports its own.

PipeWire, which SteamOS plays sound through, plays only PCM on an HDMI sink until compressed formats are allowed on it,
as ``pactl set-sink-formats`` or pavucontrol's passthrough boxes allow them. A player can then send Dolby Digital, Dolby
Digital Plus or DTS as an IEC 61937 bitstream over two channels, which the device decodes itself; Dolby TrueHD and
DTS-HD need eight channels at a high rate, so only a sink in a 7.1 profile can carry them. :func:`plan` chooses from the
device's formats and the default sink what a player sends (see :class:`Plan`), and :func:`allow` lets the sink take it,
keeping what it allowed before in a record, which :func:`restore` puts back.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from .fsutil import atomic_write_json, read_json

ASOUND = Path("/proc/asound")
RECORD = "sound-formats.json"
LPCM = 0x1
CODECS = {0x2: "ac3", 0x7: "dts", 0xA: "eac3", 0xB: "dts-hd", 0xC: "truehd"}
FORMATS = {"ac3": "ac3-iec61937", "eac3": "eac3-iec61937", "dts": "dts-iec61937", "dts-hd": "dtshd-iec61937",
           "truehd": "truehd-iec61937"}
NAMES = {"ac3": "Dolby Digital", "eac3": "Dolby Digital Plus", "dts": "DTS", "dts-hd": "DTS-HD", "truehd": "Dolby TrueHD"}
HIGH_RATE = frozenset({"dts-hd", "truehd"})
SPDIF = frozenset({"ac3", "dts"})
STEREO, SURROUND, SURROUND71 = "2.0", "5.1,2.0", "7.1,5.1,2.0"
BASIC, SPDIF_DEVICE, HDMI_DEVICE = "basic", "spdif", "hdmi"
Run = Callable[[Sequence[str]], Optional[str]]


@dataclass(frozen=True)
class Capabilities:
    """What the device on an HDMI output plays: the most PCM channels, and the compressed formats (see :data:`CODECS`)."""

    channels: int
    codecs: FrozenSet[str]
    monitor: str = ""

    def describe(self) -> str:
        formats = ", ".join(NAMES[codec] for codec in sorted(self.codecs, key=list(NAMES).index))
        who = self.monitor or "the HDMI device"
        return f"{who} plays PCM on {self.channels} channels" + (f" and {formats}" if formats else ", and no compressed format")


def parse_eld(text: str) -> Optional[Capabilities]:
    """The capabilities in an ELD as Linux shows it, or ``None`` where no device is there or the ELD is not valid.

    Each line is a name and a value, such as ``sad1_coding_type [0x2] AC-3`` and ``sad1_channels 6``; LPCM's channels
    are the most PCM channels, and the other coding types are the compressed formats.
    """
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(None, 1)
        if parts:
            fields[parts[0]] = parts[1].strip() if len(parts) > 1 else ""
    if fields.get("monitor_present") != "1" or fields.get("eld_valid") != "1":
        return None
    channels, codecs = 2, set()
    try:
        count = int(fields.get("sad_count", "0"))
    except ValueError:
        count = 0
    for index in range(count):
        coding = re.match(r"\[0x([0-9a-fA-F]+)\]", fields.get(f"sad{index}_coding_type", ""))
        if not coding:
            continue
        kind = int(coding.group(1), 16)
        try:
            sad_channels = int(fields.get(f"sad{index}_channels", "0"))
        except ValueError:
            sad_channels = 0
        if kind == LPCM:
            channels = max(channels, sad_channels)
        elif kind in CODECS:
            codecs.add(CODECS[kind])
    return Capabilities(channels, frozenset(codecs), fields.get("monitor_name", ""))


def card_capabilities(card: int, root: Path = ASOUND) -> Optional[Capabilities]:
    """What the devices on a sound card's HDMI outputs all play, or ``None`` where none is there."""
    found: List[Capabilities] = []
    for path in sorted((Path(root) / f"card{card}").glob("eld#*")):
        try:
            capabilities = parse_eld(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if capabilities:
            found.append(capabilities)
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    codecs = frozenset.intersection(*(capabilities.codecs for capabilities in found))
    return Capabilities(min(capabilities.channels for capabilities in found), codecs,
                        " and ".join(capabilities.monitor for capabilities in found if capabilities.monitor))


@dataclass(frozen=True)
class Sink:
    """A PipeWire sink as ``pactl`` lists it: the sound card behind it, its channels and the formats it allows."""

    index: int
    name: str
    card: Optional[int]
    channels: int
    formats: FrozenSet[str]
    hdmi: bool


def _pactl(args: Sequence[str]) -> Optional[str]:
    """What ``pactl`` prints, or ``None`` when it is missing or fails."""
    if not shutil.which("pactl"):
        return None
    try:
        result = subprocess.run(["pactl", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def _sink(entry: object) -> Optional[Sink]:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not isinstance(entry.get("index"), int):
        return None
    properties = entry.get("properties") if isinstance(entry.get("properties"), dict) else {}
    card: Optional[int] = None
    for key in ("alsa.card", "api.alsa.pcm.card"):
        try:
            card = int(properties[key])
            break
        except (KeyError, TypeError, ValueError):
            continue
    specification = re.search(r"(\d+)ch", str(entry.get("sample_specification", "")))
    channel_map = [part for part in str(entry.get("channel_map", "")).split(",") if part.strip()]
    channels = int(specification.group(1)) if specification else len(channel_map) or 2
    formats = frozenset(str(item).split(",")[0].strip() for item in entry.get("formats") or [] if str(item).strip())
    profile = str(properties.get("device.profile.name", ""))
    return Sink(entry["index"], entry["name"], card, channels, formats or frozenset({"pcm"}),
                "hdmi" in entry["name"].lower() or "hdmi" in profile.lower())


def sinks(run: Optional[Run] = None) -> List[Sink]:
    """Every sink ``pactl`` lists, from its JSON."""
    run = run or _pactl
    listing = run(["--format=json", "list", "sinks"])
    try:
        data = json.loads(listing) if listing else []
    except ValueError:
        return []
    return [sink for sink in map(_sink, data if isinstance(data, list) else []) if sink]


def default_sink(run: Optional[Run] = None) -> Optional[Sink]:
    """The sink sound plays on unless an app chooses another, or ``None`` where PipeWire cannot be asked."""
    run = run or _pactl
    name = (run(["get-default-sink"]) or "").strip()
    return next((sink for sink in sinks(run) if sink.name == name), None) if name else None


@dataclass(frozen=True)
class Plan:
    """What a player sends to the default sink: ``device`` and ``channels`` as Jellyfin Desktop names them, and the
    compressed formats it passes through, which the sink must allow.

    ``hdmi`` passes every format through and plays PCM on the sink's channels; ``spdif`` passes Dolby Digital and DTS
    through over two channels and encodes other surround sound to Dolby Digital, so that a sink in a stereo profile
    still carries 5.1; ``basic`` sends stereo PCM.
    """

    device: str
    channels: str
    passthrough: FrozenSet[str]

    @property
    def formats(self) -> Tuple[str, ...]:
        """The sink formats the passed-through codecs need, besides PCM."""
        return tuple(FORMATS[codec] for codec in sorted(self.passthrough))

    def describe(self) -> str:
        if self.device == BASIC:
            return "stereo PCM"
        formats = ", ".join(NAMES[codec] for codec in sorted(self.passthrough, key=list(NAMES).index))
        if self.device == SPDIF_DEVICE:
            return f"{formats} passed through, and other surround sound encoded to Dolby Digital"
        layout = "7.1" if self.channels == SURROUND71 else "5.1"
        return f"PCM up to {layout}" + (f", and {formats} passed through" if formats else "")


STEREO_PLAN = Plan(BASIC, STEREO, frozenset())


def plan(capabilities: Optional[Capabilities], sink: Optional[Sink]) -> Plan:
    """What to send to ``sink`` for the device ``capabilities`` describe: stereo PCM unless the sink is HDMI and the
    device plays more."""
    if capabilities is None or sink is None or not sink.hdmi:
        return STEREO_PLAN
    usable = frozenset(codec for codec in capabilities.codecs if codec not in HIGH_RATE or sink.channels >= 8)
    if sink.channels >= 6 and capabilities.channels >= 6:
        layout = SURROUND71 if sink.channels >= 8 and capabilities.channels >= 8 else SURROUND
        return Plan(HDMI_DEVICE, layout, usable)
    if "ac3" in usable:
        return Plan(SPDIF_DEVICE, SURROUND, usable & SPDIF)
    return STEREO_PLAN


def _record(path: Path) -> Dict[str, List[str]]:
    return {name: [str(item) for item in formats] for name, formats in read_json(path).items() if isinstance(formats, list)}


def allow(sink: Sink, formats: Iterable[str], record: Path, run: Optional[Run] = None) -> FrozenSet[str]:
    """Allow ``formats`` on ``sink`` besides those it allows; return the formats it allows afterwards.

    The formats the sink allowed before NonSteamApps first changed it are kept in ``record`` for :func:`restore`.
    """
    run = run or _pactl
    wanted = set(formats)
    if wanted <= sink.formats:
        return sink.formats
    kept = _record(record)
    if sink.name not in kept:
        kept[sink.name] = sorted(sink.formats)
        atomic_write_json(record, kept)
    allowed = ["pcm", *sorted((sink.formats | wanted) - {"pcm"})]
    run(["set-sink-formats", str(sink.index), "; ".join(allowed)])
    after = next((found for found in sinks(run) if found.name == sink.name), None)
    return after.formats if after else sink.formats


def settle(plan_: Plan, allowed: FrozenSet[str]) -> Plan:
    """``plan_`` with only the formats the sink allows passed through; Dolby Digital's encoding needs it allowed."""
    passthrough = frozenset(codec for codec in plan_.passthrough if FORMATS[codec] in allowed)
    if plan_.device == SPDIF_DEVICE and "ac3" not in passthrough:
        return STEREO_PLAN
    return Plan(plan_.device, plan_.channels, passthrough)


def restore(record: Path, run: Optional[Run] = None) -> List[str]:
    """Put back the formats each sink allowed before NonSteamApps changed them; return the sinks put back."""
    run = run or _pactl
    kept = _record(record)
    if not kept:
        Path(record).unlink(missing_ok=True)
        return []
    restored = []
    for sink in sinks(run):
        if sink.name in kept:
            if run(["set-sink-formats", str(sink.index), "; ".join(kept[sink.name] or ["pcm"])]) is not None:
                restored.append(sink.name)
    Path(record).unlink(missing_ok=True)
    return restored


def choose(record: Path, root: Optional[Path] = None, run: Optional[Run] = None) -> Tuple[Plan, str]:
    """What a player should send to the default sink now, with the sink set to allow it, and a line for the log."""
    run = run or _pactl
    root = root or ASOUND
    sink = default_sink(run)
    if sink is None:
        return STEREO_PLAN, "sound: PipeWire's default output could not be read, so stereo"
    if not sink.hdmi:
        return STEREO_PLAN, f"sound: {sink.name} is not HDMI, so stereo"
    if sink.card is None:
        return STEREO_PLAN, f"sound: the sound card behind {sink.name} is not known, so stereo"
    capabilities = card_capabilities(sink.card, root)
    if capabilities is None:
        return STEREO_PLAN, f"sound: no device reports its formats on {sink.name}, so stereo"
    wanted = plan(capabilities, sink)
    allowed = allow(sink, wanted.formats, record, run) if wanted.formats else sink.formats
    chosen = settle(wanted, allowed)
    refused = sorted(set(wanted.formats) - allowed)
    note = f"; {sink.name} did not allow {', '.join(refused)}" if refused else ""
    return chosen, f"sound: {capabilities.describe()}; sending {chosen.describe()} on {sink.name}{note}"
