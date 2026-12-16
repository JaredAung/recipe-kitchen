from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from recipe_kitchen.db import jobs
from recipe_kitchen.db.jobs import CLAIM_LEASE_SECONDS, claim_job, fail_job, finish_job


class FakeQuery:
    """Chainable stand-in for a Supabase query that records filters and updates."""

    def __init__(self, table: FakeTable) -> None:
        self.table = table
        self.filters: dict[str, Any] = {}
        self.values: dict[str, Any] | None = None

    def update(self, values: dict[str, Any]) -> FakeQuery:
        self.values = values
        return self

    def select(self, *_: Any) -> FakeQuery:
        return self

    def eq(self, column: str, value: Any) -> FakeQuery:
        self.filters[column] = value
        return self

    def limit(self, _: int) -> FakeQuery:
        return self

    def execute(self) -> SimpleNamespace:
        if self.values is None:
            return SimpleNamespace(data=[self.table.row] if self.table.row else [], error=None)
        self.table.updates.append((self.filters, self.values))
        row = self.table.row or {}
        matches = all(row.get(column) == value for column, value in self.filters.items())
        if not matches:
            return SimpleNamespace(data=[], error=None)
        self.table.row = {**row, **self.values}
        return SimpleNamespace(data=[self.table.row], error=None)


class FakeTable:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.updates: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def table(self, _: str) -> FakeQuery:
        return FakeQuery(self)


def _row(status: str, *, age_seconds: float = 0) -> dict[str, Any]:
    updated = datetime.now(UTC) - timedelta(seconds=age_seconds)
    return {
        "id": "job-1",
        "kind": "recipe",
        "status": status,
        "input": {},
        "result": None,
        "error": "",
        "updated_at": updated.isoformat(),
    }


def _use(db: FakeTable):
    return patch.object(jobs, "get_supabase_admin", return_value=db)


def test_claims_a_queued_job() -> None:
    db = FakeTable(_row("queued"))
    with _use(db):
        job = claim_job("job-1")
    assert job is not None and job.status == "running"
    assert db.updates[0][0]["status"] == "queued"


def test_second_worker_loses_the_race_for_a_queued_job() -> None:
    # Both workers read the job as queued. The first claim lands before the second.
    db = FakeTable(_row("queued"))
    stale_read = _row("queued")
    with _use(db), patch.object(jobs, "_fetch_row", return_value=stale_read):
        first = claim_job("job-1")
        second = claim_job("job-1")
    assert first is not None
    assert second is None
    assert db.row is not None and db.row["status"] == "running"


def test_fresh_running_job_is_a_duplicate_delivery() -> None:
    db = FakeTable(_row("running", age_seconds=5))
    with _use(db):
        assert claim_job("job-1") is None
    assert db.updates == []


def test_stale_running_job_is_taken_over() -> None:
    db = FakeTable(_row("running", age_seconds=CLAIM_LEASE_SECONDS + 60))
    previous = db.row["updated_at"] if db.row else None
    with _use(db):
        job = claim_job("job-1")
    assert job is not None
    filters = db.updates[0][0]
    assert filters["status"] == "running"
    assert filters["updated_at"] == previous


def test_finished_and_missing_jobs_are_skipped() -> None:
    for row in (_row("succeeded"), _row("failed"), None):
        db = FakeTable(row)
        with _use(db):
            assert claim_job("job-1") is None
        assert db.updates == []


def test_finish_and_fail_only_apply_to_running_jobs() -> None:
    db = FakeTable(_row("running"))
    with _use(db):
        assert finish_job("job-1", {"id": "abc"}) is True
        assert fail_job("job-1", "pipeline_failed") is False
    assert db.row is not None and db.row["status"] == "succeeded"
    assert all(filters["status"] == "running" for filters, _ in db.updates)
