"""Worker shutdown must never destroy a QThread that is still running.

The tests use an explicit gate instead of sleeping or relying on how long a
real module takes to decrypt, so the timeout path is deterministic.
"""

from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from esword4linux.ui.tasks import Worker


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


class _BlockingTask:
    """A task that ignores interruption until the test releases it."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, _progress):
        self.started.set()
        self.release.wait(10)
        return "late result"


def _start_blocking_worker(parent=None):
    task = _BlockingTask()
    worker = Worker(task, parent)
    worker.start()
    assert task.started.wait(5), "the worker did not start"
    return worker, task


def test_worker_shutdown_detaches_without_destroying_the_thread(app):
    worker, task = _start_blocking_worker()
    late: list[str] = []
    worker.done.connect(late.append)

    started_at = time.monotonic()
    finished = worker.shutdown(50)
    elapsed = time.monotonic() - started_at

    assert finished is False
    assert elapsed < 2.0, "closing must not wait indefinitely"
    assert worker.isRunning(), "the thread must be allowed to finish on its own"
    assert worker.parent() is None, "the parent must no longer own a running thread"

    task.release.set()
    assert worker.wait(5000)
    app.processEvents()
    assert late == [], "results emitted after shutdown must be discarded"


def test_parent_destruction_does_not_delete_a_detached_worker(app):
    parent = QObject()
    worker, task = _start_blocking_worker(parent)
    assert worker.parent() is parent
    assert worker.shutdown(50) is False

    # The original owner can now be destroyed; the detached worker outlives it
    # and is released only when its own thread finishes.
    parent.deleteLater()
    app.processEvents()
    assert worker.isRunning()

    task.release.set()
    assert worker.wait(5000)
    app.processEvents()


def test_normal_worker_still_delivers_its_result(app):
    received: list[str] = []
    worker = Worker(lambda _progress: "done")
    worker.done.connect(received.append)
    worker.start()
    assert worker.wait(5000)
    app.processEvents()
    assert received == ["done"]
    worker.deleteLater()
    app.processEvents()


def test_shutdown_of_a_finished_worker_does_not_detach_it(app):
    worker = Worker(lambda _progress: None)
    worker.start()
    assert worker.wait(5000)
    assert worker.shutdown(50) is True
    worker.deleteLater()
    app.processEvents()


def test_worker_releases_its_thread_local_crypto_handles(app, monkeypatch):
    from esword4linux.core.esword import decrypt

    released: list[bool] = []
    monkeypatch.setattr(
        decrypt, "close_thread_backend", lambda: released.append(True)
    )
    worker = Worker(lambda _progress: "done")
    worker.start()
    assert worker.wait(5000)
    app.processEvents()
    assert released, "the worker thread must release its native handles"
    worker.deleteLater()
    app.processEvents()
