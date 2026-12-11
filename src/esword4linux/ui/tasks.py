"""Qt workers to avoid blocking the UI (scan and indexing)."""

from __future__ import annotations

import threading
import traceback
import warnings

from PySide6.QtCore import QThread, Signal


#: A worker that ignores the interruption request for this long is detached
#: from its Qt parent and allowed to finish on its own.  This bounds the time
#: the window close can block without ever destroying a running QThread.
DEFAULT_SHUTDOWN_TIMEOUT_MS = 3000

#: Detached workers are kept alive here until their thread finishes.  Without
#: this reference, Python could garbage-collect the QThread object while it is
#: still running, which Qt treats as a fatal error.
_DETACHED: "set[Worker]" = set()
_DETACHED_LOCK = threading.Lock()


class Worker(QThread):
    """Run a function in the background and forward its progress."""

    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._abandoned = False
        self._detached = False
        self.finished.connect(self._release_detached)

    def run(self) -> None:  # noqa: D401
        try:
            if self._abandoned:
                return
            result = self._fn(self._emit)
        except Exception as exc:  # noqa: BLE001
            if not self._abandoned:
                traceback.print_exc()
                self.failed.emit(str(exc))
            return
        finally:
            # Native cipher handles are thread-local.  A worker thread that
            # decrypted records must release them when it ends; closing the
            # main thread's handles from here would be wrong.
            from ..core.esword.decrypt import close_thread_backend

            close_thread_backend()
        if not self._abandoned:
            self.done.emit(result)

    def _emit(self, done: int, total: int, label: str = "") -> None:
        if not self._abandoned:
            self.progress.emit(int(done), int(total), str(label))

    def shutdown(self, timeout_ms: int = DEFAULT_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop the worker without ever deleting a running QThread.

        Result signals are discarded first: once the owning window or view is
        closing, a late ``done``/``failed`` must not reach a widget that is
        about to be destroyed.  The thread is asked to interrupt and waited
        for *timeout_ms*.  If it does not finish, it is detached from its Qt
        parent and kept alive by this module until its ``finished`` signal.

        Returns ``True`` when the thread has finished, ``False`` when it was
        detached and is still running.
        """
        self._abandoned = True
        for signal in (self.progress, self.done, self.failed):
            # PySide reports "nothing connected" as a RuntimeWarning rather
            # than an exception; neither one is an error while shutting down.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                try:
                    signal.disconnect()
                except (RuntimeError, TypeError):
                    pass
        if not self.isRunning():
            # If a detached thread finished just before this call, release it
            # now instead of leaving a stale entry in the module registry.
            self._release_detached()
            return True
        self.requestInterruption()
        if timeout_ms > 0 and self.wait(int(timeout_ms)):
            return True
        self._detach()
        return False

    def _detach(self) -> None:
        """Relinquish parent ownership and keep the running thread alive."""
        try:
            self.setParent(None)
        except RuntimeError:
            # The C++ object is already gone; there is nothing left to detach.
            return
        with _DETACHED_LOCK:
            if self._detached:
                return
            self._detached = True
            _DETACHED.add(self)
        # The thread may have finished between ``isRunning()`` and here.
        if not self.isRunning():
            self._release_detached()

    def _release_detached(self) -> None:
        """Drop the module reference and schedule deletion once finished."""
        with _DETACHED_LOCK:
            if not self._detached:
                return
            self._detached = False
            _DETACHED.discard(self)
        try:
            self.deleteLater()
        except RuntimeError:
            pass
