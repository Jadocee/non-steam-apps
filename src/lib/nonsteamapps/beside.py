"""One helper process beside a running app, with a thread for each thing it does while the app runs.

The launcher starts it before it becomes the app. Each job gets a pidfd of the launcher's process, which turns readable
once the app has ended, and waits on that beside its own socket, so nothing wakes while nothing happens. A job that
fails ends alone, with its traceback in the app's log.
"""

import os
import select
import signal
import sys
import threading
from typing import Callable, Sequence

ENDINGS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def ended(app: int, timeout: float | None = 0) -> bool:
    """Whether the process behind the pidfd ``app`` ends within ``timeout`` seconds."""
    return bool(select.select([app], [], [], timeout)[0])


def log(line: str) -> None:
    """Write ``line`` to the app's log in one piece, whatever another job writes at the same time."""
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def start(jobs: Sequence[Callable[[int], object]], first: Callable[[], object], last: Callable[[], object]) -> None:
    """Fork the helper: ``first``, then each of ``jobs`` in a thread while the app runs, and ``last`` once it has ended or
    Steam ends the app's processes, however many signals that sends and whichever thread each reaches. What ``last`` runs
    ignores them."""
    app = os.pidfd_open(os.getpid())
    sys.stdout.flush()
    if os.fork():
        os.close(app)
        return
    try:
        told, teller = os.pipe()
        os.set_blocking(teller, False)
        signal.set_wakeup_fd(teller)
        for number in ENDINGS:
            signal.signal(number, lambda *_: None)
        threads = [threading.Thread(target=job, args=(app,)) for job in jobs]
        for thread in threads:
            thread.start()
        first()
        select.select([app, told], [], [])
        for number in ENDINGS:
            signal.signal(number, signal.SIG_IGN)
        last()
        if ended(app):
            for thread in threads:
                thread.join()
    finally:
        os._exit(0)
