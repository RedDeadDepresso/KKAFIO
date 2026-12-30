"""Parse card files in separate processes. Unpacking and hashing a card is mostly pure Python,
which holds the GIL, so threads can't run it on more than one core."""

import os
import signal
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from kkafio.cards import scan_session
from kkafio.cards.cache_io import file_fp
from kkafio.core.logger import logger

# Starting processes costs time, so a few files are left to the caller's threads.
MIN_FILES = 24
MAX_PROCESSES = 8


def _ignore_stop_signals() -> None:
    """A Stop request is handled by the main process, which then shuts the workers down."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)


def prefill(kind: str, paths: list[Path], worker: Callable[[Path], object]) -> None:
    """Run worker(path) in processes and remember each result in the scan session under
    (kind, path, fingerprint). `worker` must be a module-level function. Does nothing outside
    a session, on one core or for few files; whatever fails is left for the caller to read."""
    cpus = os.cpu_count() or 1
    if not scan_session.active() or cpus < 2:
        return
    todo = {}
    for path in paths:
        key = (kind, str(path), tuple(file_fp(path)))
        if not scan_session.contains(key):
            todo[key] = path
    if len(todo) < MIN_FILES:
        return
    try:
        with ProcessPoolExecutor(max_workers=min(MAX_PROCESSES, cpus),
                                 initializer=_ignore_stop_signals) as pool:
            futures = {pool.submit(worker, path): key for key, path in todo.items()}
            try:
                for future in as_completed(futures):
                    if future.exception() is None:
                        scan_session.memoized(futures[future], future.result)
            except BaseException:
                pool.shutdown(cancel_futures=True)      # stopped: drop the queued files
                raise
    except (OSError, RuntimeError) as e:                # includes BrokenProcessPool
        logger.debug("CACHE", f"Parsing in processes failed: {type(e).__name__}: {e}")
