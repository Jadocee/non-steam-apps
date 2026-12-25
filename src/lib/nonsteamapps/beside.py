"""One helper process beside a running app, with a thread for each thing it does while the app runs.

The launcher starts it before it becomes the app. Each job gets a pidfd of the launcher's process, which turns readable
once the app has ended, and waits on that beside its own socket, so nothing wakes while nothing happens. A job that
fails ends alone, with its traceback in the app's log.
"""

import contextlib
import os
import select
import signal
import sys
import threading
from typing import Callable, Sequence


def ended(app: int, timeout: float | None = 0) -> bool:
    """Whether the process behind the pidfd ``app`` ends within ``timeout`` seconds."""
    return bool(select.select([app], [], [], timeout)[0])


def log(line: str) -> None:
    """Write ``line`` to the app's log in one piece, whatever another job writes at the same time."""
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def start(jobs: Sequence[Callable[[int], object]], first: Callable[[], object], last: Callable[[], object]) -> None:
    """Fork the helper: ``first``, then each of ``jobs`` in a thread while the app runs, and ``last`` once it has ended or
    Steam ends the app's processes."""
    app = os.pidfd_open(os.getpid())
    sys.stdout.flush()
    if os.fork():
        os.close(app)
        return
    try:
        threads = [threading.Thread(target=job, args=(app,)) for job in jobs]
        with contextlib.suppress(KeyboardInterrupt):
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(number, signal.default_int_handler)
            for thread in threads:
                thread.start()
            first()
            ended(app, None)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, lambda *_: None)
        last()
        if ended(app):
            for thread in threads:
                thread.join()
    finally:
        os._exit(0)
