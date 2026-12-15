"""Pytest fixtures for isolated settings and optional corpus tests."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest

# A TEST session is created before any Settings object. The application
# validates the session marker and confines every TEST write to this root.
from esword4linux.config import (  # noqa: E402
    TEST_ROOT_ENV,
    TEST_SESSION_ENV,
    Settings,
    cleanup_test_session,
    create_test_session,
)

_SESSION_CONTEXT = create_test_session(prefix="esword4linux-tests-")

from esword4linux.core.catalog import Catalog  # noqa: E402
from esword4linux.core.store import ContentStore  # noqa: E402

try:
    from support import CORPUS, corpus_available
except ImportError:  # pragma: no cover - package-style collection
    from tests.support import CORPUS, corpus_available


_ENV_KEYS = (
    "ESWORD4LINUX_PROFILE",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    TEST_ROOT_ENV,
    TEST_SESSION_ENV,
)


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    """Remove the session-level TEST root only after pytest is done."""
    cleanup_test_session(_SESSION_CONTEXT)


@pytest.fixture(autouse=True)
def isolated_crypto_policy():
    """Never leak a resolved crypto policy or counters between tests.

    The suite can be run with any ``ESWORD4LINUX_NATIVE_CRYPTO`` value; each
    test starts from the process environment and any test that simulates a
    missing/incompatible library must set its own policy explicitly.
    """
    from esword4linux.core.esword import decrypt

    decrypt.reset_for_tests()
    yield
    decrypt.reset_for_tests()


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path):
    """Give every test its own exclusive TEST session.

    The session root is created by the application contract, not by a bare
    ``mkdtemp``: it carries the session token and the TEST profile marker that
    ``_test_roots`` requires. The previous session environment is restored
    after the test so subprocesses and later tests cannot inherit it.
    """
    import esword4linux.config as config

    saved = {key: os.environ.get(key) for key in _ENV_KEYS}
    session = config.create_test_session(
        root=tmp_path,
        adopt_existing=True,
        config_name="xdg-config",
        cache_name="xdg-cache",
    )
    try:
        yield
    finally:
        config.cleanup_test_session(session)
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        config.reset_context_for_tests()
        config._CURRENT_CONTEXT = _SESSION_CONTEXT


@pytest.fixture
def independent_root(tmp_path):
    """A temporary directory outside the current TEST session root."""
    path = Path(tempfile.mkdtemp(prefix="esw-independent-", dir=tmp_path.parent))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def empty_settings(tmp_path):
    """Settings pointing at a temporary, empty catalog."""
    return Settings(resources_dir="", cache_dir=str(tmp_path / "cache"))


@pytest.fixture
def populated_settings(tmp_path):
    """Settings with synthetic catalog rows for widget tests."""
    settings = Settings(resources_dir="", cache_dir=str(tmp_path / "cache"))
    catalog = Catalog(settings.catalog_db)
    catalog.close()
    ContentStore(settings.content_db).close()
    rows = [
        ("bible/test.bblx", "bible/test.bblx", "test.bblx", "bblx",
         "bible", "bible", "Test Bible", "TB", "es", 0, 10, 100, 1.0, "pending"),
        ("comment/test.cmti", "comment/test.cmti", "test.cmti", "cmti",
         "commentary", "commentary", "Test Commentary", "TC", "es", 0, 10, 100, 1.0, "pending"),
        ("dict/test.dctx", "dict/test.dctx", "test.dctx", "dctx",
         "dictionary", "dictionary", "Test Dictionary", "TD", "en", 0, 10, 100, 1.0, "pending"),
    ]
    conn = sqlite3.connect(settings.catalog_db)
    try:
        conn.executemany(
            "INSERT INTO module(path, rel_path, filename, ext, structure, kind, "
            "title, abbreviation, language, encrypted, entries, size, mtime, "
            "index_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return settings


@pytest.fixture
def corpus_context(tmp_path):
    """Real AppContext scanned from ESWORD4LINUX_TEST_CORPUS."""
    if not corpus_available():
        pytest.skip("set ESWORD4LINUX_TEST_CORPUS to a folder with e-Sword modules")
    from esword4linux.core.context import AppContext

    settings = Settings(resources_dir=str(CORPUS), cache_dir=str(tmp_path / "cache"))
    ctx = AppContext(settings)
    ctx.catalog.scan(CORPUS)
    yield ctx
    ctx.close_all()


@pytest.fixture
def corpus_catalog(tmp_path):
    """Catalog scanned from ESWORD4LINUX_TEST_CORPUS."""
    if not corpus_available():
        pytest.skip("set ESWORD4LINUX_TEST_CORPUS to a folder with e-Sword modules")
    catalog = Catalog(tmp_path / "catalog.db")
    catalog.scan(CORPUS)
    yield catalog
    catalog.close()
