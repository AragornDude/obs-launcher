"""Long-running work (downloads, container builds) with streaming logs and cancellation.

UI-agnostic: the CLI prints log lines, the GUI forwards them to the build drawer.
"""

from __future__ import annotations

import itertools
import threading
import traceback
from typing import Any, Callable, Optional

from .util import LauncherError

_ids = itertools.count(1)

PENDING, RUNNING, DONE, FAILED, CANCELLED = "pending", "running", "done", "failed", "cancelled"


class Job:
    def __init__(self, title: str):
        self.id = next(_ids)
        self.title = title
        self.state = PENDING
        self.lines: list[str] = []
        self.result: Any = None
        self.error: Optional[str] = None
        self.cancel_event = threading.Event()
        self._cancel_hooks: list[Callable[[], None]] = []
        self._log_listeners: list[Callable[["Job", str], None]] = []
        self._state_listeners: list[Callable[["Job"], None]] = []
        self._lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None

    # ---- logging
    def log(self, line: str) -> None:
        for part in str(line).splitlines() or [""]:
            with self._lock:
                self.lines.append(part)
                listeners = list(self._log_listeners)
            for fn in listeners:
                fn(self, part)

    def on_log(self, fn: Callable[["Job", str], None]) -> None:
        self._log_listeners.append(fn)

    def on_state(self, fn: Callable[["Job"], None]) -> None:
        self._state_listeners.append(fn)

    def _set_state(self, state: str) -> None:
        self.state = state
        for fn in list(self._state_listeners):
            fn(self)

    # ---- cancellation
    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def add_cancel_hook(self, fn: Callable[[], None]) -> None:
        """Register an action (e.g. `podman kill`) to run when the job is cancelled."""
        self._cancel_hooks.append(fn)
        if self.cancelled:
            fn()

    def remove_cancel_hook(self, fn: Callable[[], None]) -> None:
        try:
            self._cancel_hooks.remove(fn)
        except ValueError:
            pass

    def cancel(self) -> None:
        if self.cancel_event.is_set() or self.state not in (PENDING, RUNNING):
            return
        self.cancel_event.set()
        self.log("Cancellation requested ...")
        for fn in list(self._cancel_hooks):
            try:
                fn()
            except Exception as exc:  # pragma: no cover - best effort
                self.log(f"cancel hook failed: {exc}")

    def check_cancel(self) -> None:
        if self.cancelled:
            raise LauncherError("Cancelled.")

    # ---- execution
    def run(self, fn: Callable[["Job"], Any]) -> Any:
        """Run synchronously in the current thread."""
        self._set_state(RUNNING)
        try:
            self.result = fn(self)
        except LauncherError as exc:
            self.error = str(exc)
            self.log(f"ERROR: {exc}")
            self._set_state(CANCELLED if self.cancelled else FAILED)
            raise
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.log(traceback.format_exc())
            self._set_state(FAILED)
            raise
        self._set_state(DONE)
        return self.result

    def start(self, fn: Callable[["Job"], Any]) -> "Job":
        """Run in a background thread."""

        def target():
            try:
                self.run(fn)
            except Exception:
                pass  # state/error already recorded

        self.thread = threading.Thread(target=target, name=f"job-{self.id}", daemon=True)
        self.thread.start()
        return self
