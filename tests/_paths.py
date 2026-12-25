"""Make the installer's Python package importable from the tests, on a Steam Machine whatever device runs them.

``NONSTEAMAPPS_DMI`` and ``NONSTEAMAPPS_DEVICE_TREE`` point NonSteamApps at the tables in ``fakes/dmi`` and
``fakes/device-tree``, and ``NONSTEAMAPPS_PROCESSOR`` names the processor (see :mod:`nonsteamapps.device`), read once, as
on a device, and taken by the processes the tests start; :func:`on_device` makes another device the one the tests run
on.
"""

import contextlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "src" / "lib"
FAKES = ROOT / "tests" / "fakes"
ARM64 = ("steam-frame", "arm64-pc")

if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))


def as_device(name):
    """The variables that make NonSteamApps take the device it runs on for the one ``name`` names in ``fakes``, or for one it
    does not know, as ``arm64-pc``, which has no tables there."""
    return {
        "NONSTEAMAPPS_DMI": str(FAKES / "dmi" / name),
        "NONSTEAMAPPS_DEVICE_TREE": str(FAKES / "device-tree" / name),
        "NONSTEAMAPPS_PROCESSOR": "aarch64" if name in ARM64 else "x86_64",
    }


os.environ.update(as_device("steam-machine"))

from nonsteamapps import device  # noqa: E402

device.current.cache_clear()
device.current()


@contextlib.contextmanager
def on_device(name):
    """Run the block as on the device ``name`` names in ``fakes``, for this process and those it starts."""
    before = {variable: os.environ[variable] for variable in as_device(name)}
    os.environ.update(as_device(name))
    device.current.cache_clear()
    try:
        yield device.current()
    finally:
        os.environ.update(before)
        device.current.cache_clear()
        device.current()
