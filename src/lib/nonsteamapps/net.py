"""What NonSteamApps itself fetches, its projects' releases, icons and its own updates, sent with its own user agent."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Optional

TIMEOUT = 30
CHUNK = 1 << 18


def request(url: str, accept: str = "", etag: str = ""):
    import urllib.request
    headers = {"User-Agent": "nonsteamapps", **({"Accept": accept} if accept else {}), **({"If-None-Match": etag} if etag else {})}
    return urllib.request.Request(url, headers=headers)


@contextmanager
def _answer(url: str, accept: str = "", etag: str = "") -> Iterator:
    """The server's answer to ``url``. One that makes no sense or breaks off is an ``OSError``, as one that never comes is."""
    import http.client
    import urllib.request
    try:
        with urllib.request.urlopen(request(url, accept, etag), timeout=TIMEOUT) as response:
            yield response
    except http.client.IncompleteRead as exc:
        raise OSError("the connection closed before the end of the answer") from exc
    except http.client.HTTPException as exc:
        raise OSError(f"the server's answer cannot be read: {exc!r}") from exc


def _whole(received: int, size: int) -> None:
    """Raise an ``OSError`` where a connection closed early, which Python's ``read`` with a limit takes for the answer's end."""
    if received < size:
        raise OSError(f"the connection closed after {received} of {size} bytes")


def fetch_bytes(url: str, accept: str = "", most: Optional[int] = None) -> bytes:
    """What ``url`` holds, or no more than its first ``most`` bytes."""
    with _answer(url, accept) as response:
        data, size = response.read(most), _size(response)
    _whole(len(data), size if most is None else min(size, most))
    return data


def fetch_text(url: str, accept: str = "") -> str:
    return fetch_bytes(url, accept).decode("utf-8")


def final_url(url: str) -> str:
    """Where ``url`` leads after its redirects."""
    with _answer(url) as response:
        return response.geturl()


def download(url: str, target: Path, progress: Optional[Callable[[int, int], None]] = None, etag: str = "") -> str:
    """Save ``url`` as ``target``, which never holds part of a download, and return its ETag, or "" from a server that gives none.
    With the ``etag`` of a copy had before, a server that still has that copy answers with an ``HTTPError`` 304.

    After each part received, ``progress`` hears the bytes received so far and the download's size, which is 0
    when the server does not give it.
    """
    target = Path(target)
    partial = target.with_name(target.name + ".part")
    try:
        with _answer(url, etag=etag) as response, open(partial, "wb") as output:
            size, received = _size(response), 0
            for chunk in iter(lambda: response.read(CHUNK), b""):
                output.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, size)
            _whole(received, size)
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
