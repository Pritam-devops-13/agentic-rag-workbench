from __future__ import annotations

import pytest

pytest.importorskip("psycopg")

from ai_engineer_lab.evaluation.feedback_store import FeedbackStore, postgres_feedback_store


class FakeCursor:
    def __init__(self, fetchone_result=None, fetchall_result=None, rowcount=1):
        self.executed: list[tuple] = []
        self._fetchone_result = fetchone_result
        self._fetchall_result = fetchall_result if fetchall_result is not None else []
        self.rowcount = rowcount

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def execute(self, query, params=None):
        self.executed.append((query, params))

    def fetchone(self):
        return self._fetchone_result

    def fetchall(self):
        return self._fetchall_result


class FakeConnection:
    def __init__(self, cursor: FakeCursor):
        self._cursor = cursor
        self.commit_calls = 0
        self.closed = False

    def cursor(self, row_factory=None):
        return self._cursor

    def commit(self):
        self.commit_calls += 1

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True
        return False


def test_postgres_feedback_store_connects_sets_up_and_closes(monkeypatch) -> None:
    import ai_engineer_lab.evaluation.feedback_store as module

    fake_cursor = FakeCursor()
    fake_connection = FakeConnection(fake_cursor)
    calls = {}

    def fake_connect(conn_string):
        calls["conn_string"] = conn_string
        return fake_connection

    monkeypatch.setattr(module.psycopg, "connect", fake_connect)

    with postgres_feedback_store("postgresql://example/feedback") as store:
        assert isinstance(store, module.FeedbackStore)

    assert calls["conn_string"] == "postgresql://example/feedback"
    assert fake_connection.closed is True
    assert any("CREATE TABLE IF NOT EXISTS eval_feedback" in q for q, _ in fake_cursor.executed)


class TestRecordJudgment:
    def test_rejects_blank_sample_id(self) -> None:
        store = FeedbackStore(FakeConnection(FakeCursor()))
        with pytest.raises(ValueError):
            store.record_judgment("  ", "run-1", 0.8, "ok")

    def test_rejects_blank_run_id(self) -> None:
        store = FeedbackStore(FakeConnection(FakeCursor()))
        with pytest.raises(ValueError):
            store.record_judgment("sample-1", "  ", 0.8, "ok")

    def test_upserts_and_commits(self) -> None:
        cursor = FakeCursor()
        connection = FakeConnection(cursor)
        store = FeedbackStore(connection)

        store.record_judgment("sample-1", "run-1", 0.8, "looks correct")

        query, params = cursor.executed[0]
        assert "INSERT INTO eval_feedback" in query
        assert "ON CONFLICT" in query
        assert params == ("", "sample-1", "run-1", 0.8, "looks correct")
        assert connection.commit_calls == 1


class TestRecordHumanFeedback:
    def test_rejects_invalid_label(self) -> None:
        store = FeedbackStore(FakeConnection(FakeCursor()))
        with pytest.raises(ValueError):
            store.record_human_feedback("sample-1", "run-1", "maybe")

    def test_rejects_blank_ids(self) -> None:
        store = FeedbackStore(FakeConnection(FakeCursor()))
        with pytest.raises(ValueError):
            store.record_human_feedback("", "run-1", "approve")

    def test_updates_and_commits_when_row_exists(self) -> None:
        cursor = FakeCursor(rowcount=1)
        connection = FakeConnection(cursor)
        store = FeedbackStore(connection)

        store.record_human_feedback("sample-1", "run-1", "approve", "looks right")

        query, params = cursor.executed[0]
        assert "UPDATE eval_feedback" in query
        assert params == ("approve", "looks right", "", "sample-1", "run-1")
        assert connection.commit_calls == 1

    def test_raises_when_no_matching_row(self) -> None:
        cursor = FakeCursor(rowcount=0)
        connection = FakeConnection(cursor)
        store = FeedbackStore(connection)

        with pytest.raises(ValueError):
            store.record_human_feedback("sample-1", "run-1", "reject")

        assert connection.commit_calls == 0


class TestGetScoresForRun:
    def test_rejects_blank_run_id(self) -> None:
        store = FeedbackStore(FakeConnection(FakeCursor()))
        with pytest.raises(ValueError):
            store.get_scores_for_run("  ")

    def test_returns_scores(self) -> None:
        cursor = FakeCursor(fetchall_result=[(0.8,), (0.6,)])
        store = FeedbackStore(FakeConnection(cursor))

        assert store.get_scores_for_run("run-1") == [0.8, 0.6]


class TestGetLatestRunId:
    def test_returns_none_when_empty(self) -> None:
        cursor = FakeCursor(fetchone_result=None)
        store = FeedbackStore(FakeConnection(cursor))

        assert store.get_latest_run_id() is None

    def test_returns_run_id_when_present(self) -> None:
        cursor = FakeCursor(fetchone_result={"run_id": "run-2", "latest": "2026-08-26"})
        store = FeedbackStore(FakeConnection(cursor))

        assert store.get_latest_run_id() == "run-2"

    def test_excludes_before_run_id(self) -> None:
        cursor = FakeCursor(fetchone_result={"run_id": "run-1", "latest": "2026-08-25"})
        store = FeedbackStore(FakeConnection(cursor))

        assert store.get_latest_run_id(before="run-2") == "run-1"
        query, params = cursor.executed[0]
        assert params == ("", "run-2")


class TestTenantScope:
    """Every statement carries the store's tenant, so organizations never see each other's rows."""

    def _store(self, tenant_id, cursor=None):
        cursor = cursor or FakeCursor(fetchone_result={"run_id": "r", "latest": "t"})
        return FeedbackStore(FakeConnection(cursor), tenant_id), cursor

    def test_a_judgment_is_written_under_the_stores_tenant(self) -> None:
        store, cursor = self._store("org_A")

        store.record_judgment("s", "r", 0.5, "ok")

        query, params = cursor.executed[0]
        assert "ON CONFLICT (tenant_id, sample_id, run_id)" in query
        assert params[0] == "org_A"

    def test_feedback_can_only_touch_the_stores_own_rows(self) -> None:
        store, cursor = self._store("org_A")

        store.record_human_feedback("s", "r", "approve")

        query, params = cursor.executed[0]
        assert "tenant_id = %s" in query and params[2] == "org_A"

    def test_scores_are_read_only_for_the_stores_tenant(self) -> None:
        store, cursor = self._store("org_A", FakeCursor(fetchall_result=[(0.5,)]))

        store.get_scores_for_run("r")

        query, params = cursor.executed[0]
        assert "tenant_id = %s" in query and params == ("org_A", "r")

    @pytest.mark.parametrize("before", [None, "run-2"])
    def test_the_latest_run_is_the_latest_of_the_stores_tenant_only(self, before) -> None:
        store, cursor = self._store("org_A")

        store.get_latest_run_id(before=before)

        query, params = cursor.executed[0]
        assert "tenant_id = %s" in query and params[0] == "org_A"

    def test_the_default_scope_is_the_single_user_one(self) -> None:
        cursor = FakeCursor()
        FeedbackStore(FakeConnection(cursor)).record_judgment("s", "r", 0.5, "ok")

        assert cursor.executed[0][1][0] == ""

    def test_the_factory_passes_the_tenant_to_the_store(self, monkeypatch) -> None:
        import ai_engineer_lab.evaluation.feedback_store as module

        monkeypatch.setattr(module.psycopg, "connect", lambda uri: FakeConnection(FakeCursor()))

        with postgres_feedback_store("postgresql://x/y", tenant_id="org_B") as store:
            assert store._tenant_id == "org_B"


class TestMigration:
    def test_a_table_without_a_tenant_key_is_migrated_under_a_lock(self) -> None:
        cursor = FakeCursor(fetchall_result=[("sample_id",), ("run_id",)])
        FeedbackStore(FakeConnection(cursor)).setup()

        statements = [query for query, _ in cursor.executed]
        assert any("pg_advisory_xact_lock" in q for q in statements)
        assert any("ADD PRIMARY KEY (tenant_id, sample_id, run_id)" in q for q in statements)

    def test_a_table_that_already_has_it_is_left_alone(self) -> None:
        cursor = FakeCursor(fetchall_result=[("tenant_id",), ("sample_id",), ("run_id",)])
        FeedbackStore(FakeConnection(cursor)).setup()

        assert not any("ALTER TABLE" in query for query, _ in cursor.executed)
