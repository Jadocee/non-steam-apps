"""Let other devices reach an app through firewalld, the firewall SteamOS ships.

Checking needs no privileges. Opening or closing a port runs ``firewall-cmd`` through ``sudo``,
which asks for the user's password on the terminal. Each change is made in every zone in use,
both for now and permanently.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Dict, List, Sequence

from . import device
from .account import sudo

LINK_ZONE = "nm-shared"
Ports = Dict[str, List[str]]


class Firewall:
    def __init__(self, command: str = "firewall-cmd", sudo: str = "sudo") -> None:
        self.command = command
        self.sudo = sudo

    def _query(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.command, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False
        )

    def running(self) -> bool:
        if not shutil.which(self.command):
            return False
        try:
            result = self._query("--state")
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and result.stdout.strip() == "running"

    def zones(self) -> List[str]:
        """The zones in use, or the default zone when none has an interface. A Steam Frame's own links, over USB and from the
        computer that streams to it, are in a zone of NetworkManager's that no other device is on."""
        output = self._query("--get-active-zones").stdout
        active = [line.split()[0] for line in output.splitlines() if line[:1].strip()]
        if device.current().frame:
            active = [zone for zone in active if zone != LINK_ZONE]
        return active or [self._query("--get-default-zone").stdout.strip() or "public"]

    def closed(self, ports: Sequence[str]) -> Ports:
        """The ports that each zone in use does not let in yet."""
        found: Ports = {}
        for zone in self.zones():
            missing = [port for port in ports if self._query(f"--zone={zone}", f"--query-port={port}").returncode != 0]
            if missing:
                found[zone] = missing
        return found

    def change(self, action: str, ports: Ports) -> None:
        """``add`` or ``remove`` ports, permanently and for now."""
        commands = []
        for zone, zone_ports in ports.items():
            change = [f"--zone={zone}", *(f"--{action}-port={port}" for port in zone_ports)]
            commands += [[self.command, "--permanent", *change], [self.command, *change]]
        sudo(commands, self.sudo)
