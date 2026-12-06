import pytest

from backend.database import connection as db_connection


class _Cursor:
    def __init__(self, execute_error=None):
        self.execute_error = execute_error

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        if self.execute_error is not None:
            raise self.execute_error


class _Connection:
    def __init__(self, commit_error=None, cursor_error=None, execute_error=None):
        self.commit_error = commit_error
        self.cursor_error = cursor_error
        self.execute_error = execute_error
        self.rollback_calls = 0
        self.commit_calls = 0

    def rollback(self):
        self.rollback_calls += 1

    def commit(self):
        self.commit_calls += 1
        if self.commit_error is not None:
            raise self.commit_error

    def cursor(self, **kwargs):
        if self.cursor_error is not None:
            raise self.cursor_error
        return _Cursor(self.execute_error)


def _patch_pool(monkeypatch, connection):
    acquired = []
    released = []

    def fake_get_conn(pool_name=None):
        acquired.append(pool_name)
        return connection

    def fake_release_conn(conn, pool_name=None):
        released.append((conn, pool_name))

    monkeypatch.setattr(db_connection, "get_conn", fake_get_conn)
    monkeypatch.setattr(db_connection, "release_conn", fake_release_conn)
    return acquired, released


@pytest.mark.no_db
def test_connection_scope_rolls_back_and_releases_after_success(monkeypatch):
    conn = _Connection()
    acquired, released = _patch_pool(monkeypatch, conn)

    with db_connection.connection_scope("test") as acquired_conn:
        acquired_conn.commit()

    assert acquired == ["test"]
    assert conn.commit_calls == 1
    assert conn.rollback_calls == 1
    assert released == [(conn, "test")]


@pytest.mark.no_db
def test_connection_scope_rolls_back_and_releases_after_query_failure(monkeypatch):
    conn = _Connection(execute_error=RuntimeError("query failed"))
    _acquired, released = _patch_pool(monkeypatch, conn)

    with pytest.raises(RuntimeError, match="query failed"):
        with db_connection.connection_scope("production"):
            with conn.cursor() as cur:
                cur.execute("SELECT broken")

    assert conn.rollback_calls == 1
    assert released == [(conn, "production")]


@pytest.mark.no_db
def test_connection_scope_rolls_back_after_commit_failure(monkeypatch):
    conn = _Connection(commit_error=RuntimeError("commit failed"))
    _acquired, released = _patch_pool(monkeypatch, conn)

    with pytest.raises(RuntimeError, match="commit failed"):
        with db_connection.connection_scope("test") as acquired_conn:
            acquired_conn.commit()

    assert conn.commit_calls == 1
    assert conn.rollback_calls == 1
    assert released == [(conn, "test")]


@pytest.mark.no_db
def test_connection_scope_cleans_up_cursor_creation_failure(monkeypatch):
    conn = _Connection(cursor_error=RuntimeError("cursor failed"))
    _acquired, released = _patch_pool(monkeypatch, conn)

    with pytest.raises(RuntimeError, match="cursor failed"):
        with db_connection.connection_scope("test") as acquired_conn:
            acquired_conn.cursor()

    assert conn.rollback_calls == 1
    assert released == [(conn, "test")]


@pytest.mark.no_db
def test_connection_scope_does_not_release_when_acquisition_fails(monkeypatch):
    released = []

    def fail_get_conn(pool_name=None):
        raise RuntimeError("acquisition failed")

    monkeypatch.setattr(db_connection, "get_conn", fail_get_conn)
    monkeypatch.setattr(
        db_connection,
        "release_conn",
        lambda conn, pool_name=None: released.append((conn, pool_name)),
    )

    with pytest.raises(RuntimeError, match="acquisition failed"):
        with db_connection.connection_scope("production"):
            pass

    assert released == []


@pytest.mark.no_db
def test_connection_scope_finishes_read_only_transaction(monkeypatch):
    conn = _Connection()
    _acquired, released = _patch_pool(monkeypatch, conn)

    with db_connection.connection_scope("test") as acquired_conn:
        with acquired_conn.cursor() as cur:
            cur.execute("SELECT 1")

    assert conn.rollback_calls == 1
    assert released == [(conn, "test")]


@pytest.mark.no_db
def test_connection_scope_releases_to_the_pool_used_for_acquisition(monkeypatch):
    connections = {"test": _Connection(), "production": _Connection()}
    acquired = []
    released = []

    def fake_get_conn(pool_name=None):
        acquired.append(pool_name)
        return connections[pool_name]

    def fake_release_conn(conn, pool_name=None):
        released.append((conn, pool_name))

    monkeypatch.setattr(db_connection, "get_conn", fake_get_conn)
    monkeypatch.setattr(db_connection, "release_conn", fake_release_conn)

    with db_connection.connection_scope("test"):
        pass
    with db_connection.connection_scope("production"):
        pass

    assert acquired == ["test", "production"]
    assert released == [
        (connections["test"], "test"),
        (connections["production"], "production"),
    ]
