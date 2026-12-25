"""Downloads for Helium's and KytyPS5's releases, Eden-NX2's branch and NonSteamApps' own updates, sent with NonSteamApps' user agent."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

TIMEOUT = 30
CHUNK = 1 << 18


def request(url: str, accept: str = "", etag: str = ""):
    import urllib.request
    headers = {"User-Agent": "nonsteamapps", **({"Accept": accept} if accept else {}), **({"If-None-Match": etag} if etag else {})}
    return urllib.request.Request(url, headers=headers)


def fetch_bytes(url: str, accept: str = "") -> bytes:
    import urllib.request
    with urllib.request.urlopen(request(url, accept), timeout=TIMEOUT) as response:
        return response.read()


def fetch_text(url: str, accept: str = "") -> str:
    return fetch_bytes(url, accept).decode("utf-8")


def final_url(url: str) -> str:
    """Where ``url`` leads after its redirects."""
    import urllib.request
    with urllib.request.urlopen(request(url), timeout=TIMEOUT) as response:
        return response.geturl()


def download(url: str, target: Path, progress: Optional[Callable[[int, int], None]] = None, etag: str = "") -> str:
    """Save ``url`` as ``target``, which never holds part of a download, and return its ETag, or "" from a server that gives none.
    With the ``etag`` of a copy had before, a server that still has that copy answers with an ``HTTPError`` 304.

    After each part received, ``progress`` hears the bytes received so far and the download's size, which is 0
    when the server does not give it.
    """
    import urllib.request
    target = Path(target)
    partial = target.with_name(target.name + ".part")
    try:
        with urllib.request.urlopen(request(url, etag=etag), timeout=TIMEOUT) as response, open(partial, "wb") as output:
            size, received = _size(response), 0
            for chunk in iter(lambda: response.read(CHUNK), b""):
                output.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, size)
        os.replace(partial, target)
        return response.headers.get("ETag") or ""
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _size(response) -> int:
    try:
        return max(int(response.headers.get("Content-Length") or 0), 0)
    except (AttributeError, TypeError, ValueError):
        return 0
