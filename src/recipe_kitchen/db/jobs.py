"""Insert, claim, and finish async jobs. SQS only carries the job id."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from postgrest.exceptions import APIError

from recipe_kitchen.db.supabase import get_supabase_admin
from recipe_kitchen.queue.sqs import enqueue
from recipe_kitchen.schemas.jobs import Job, JobKind
from recipe_kitchen.services.ingestion.video_to_bucket import delete_video, upload_local_video

logger = logging.getLogger(__name__)

# A `running` job touched this recently is a duplicate delivery, not a dead worker.
# Keep it well below the SQS visibility timeout (900s) so real redeliveries get through.
CLAIM_LEASE_SECONDS = 300


def _execute(result: Any, action: str) -> list[dict[str, Any]]:
    """Return rows from a Supabase response, or raise on failure."""
    error = getattr(result, "error", None)
    if error:
        raise RuntimeError(f"Failed to {action}: {error}")
    data = result.data or []
    if not data:
        raise RuntimeError(f"Failed to {action}: empty response")
    return data


def _job(row: dict[str, Any]) -> Job:
    """Build a `Job` from a jobs table row."""
    return Job(
        id=str(row["id"]),
        kind=row["kind"],
        status=row["status"],
        input=row.get("input") or {},
        result=row.get("result"),
        error=row.get("error") or "",
    )


def enqueue_job(kind: JobKind, payload: dict[str, Any]) -> str:
    """Insert a queued job, publish its id to SQS, and return the id.

    Deletes the row if SQS send fails so the client can retry the POST.
    """
    try:
        inserted = _execute(
            get_supabase_admin()
            .table("jobs")
            .insert({"kind": kind, "status": "queued", "input": payload})
            .execute(),
            "insert job",
        )
    except APIError as exc:
        raise RuntimeError(f"Failed to insert job: {exc}") from exc
    job_id = str(inserted[0]["id"])
    try:
        enqueue(job_id)
    except Exception:
        get_supabase_admin().table("jobs").delete().eq("id", job_id).execute()
        raise RuntimeError("Failed to enqueue job") from None
    return job_id


def enqueue_upload_job(
    kind: JobKind,
    tmp_path: Path,
    *,
    suffix: str,
    original_filename: str | None,
) -> str:
    """Upload a local video, enqueue an audio/video job, and return the job id.

    Removes the object if enqueue fails after the upload.
    """
    object_path = f"uploads/{uuid4().hex}/video{suffix}"
    upload_local_video(tmp_path, object_path)
    try:
        return enqueue_job(
            kind,
            {"video": object_path, "original_filename": original_filename},
        )
    except Exception:
        delete_video(object_path)
        raise


def _fetch_row(job_id: str) -> dict[str, Any] | None:
    """Return a raw jobs row by id, or `None` if it does not exist."""
    try:
        result = get_supabase_admin().table("jobs").select("*").eq("id", job_id).limit(1).execute()
    except APIError as exc:
        raise RuntimeError(f"Failed to fetch job: {exc}") from exc
    error = getattr(result, "error", None)
    if error:
        raise RuntimeError(f"Failed to fetch job: {error}")
    rows = result.data or []
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        raise RuntimeError("Failed to fetch job: unexpected row")
    return row


def fetch_job(job_id: str) -> Job | None:
    """Return a job by id, or `None` if it does not exist."""
    row = _fetch_row(job_id)
    return _job(row) if row is not None else None


def _age_seconds(updated_at: object, now: datetime) -> float | None:
    """Seconds since an ISO timestamp, or `None` when it is missing or unreadable."""
    if not isinstance(updated_at, str):
        return None
    try:
        return (now - datetime.fromisoformat(updated_at)).total_seconds()
    except ValueError:
        return None


def claim_job(job_id: str) -> Job | None:
    """Atomically move a job to `running`. Returns `None` if it should not run here.

    The update is conditional on the state that was read, so when several
    workers receive the same job, exactly one wins:

    - A `queued` job is claimed only while it is still `queued`.
    - A `running` job is a duplicate delivery if it was touched within
      `CLAIM_LEASE_SECONDS`. Past the lease its worker is presumed dead (SQS only
      redelivers after the visibility timeout), and it is taken over only if it
      is unchanged since it was read.
    - Finished or missing jobs are skipped.
    """
    row = _fetch_row(job_id)
    if row is None or row["status"] in {"succeeded", "failed"}:
        return None
    now = datetime.now(UTC)
    query = (
        get_supabase_admin()
        .table("jobs")
        .update({"status": "running", "updated_at": now.isoformat()})
        .eq("id", job_id)
    )
    if row["status"] == "queued":
        query = query.eq("status", "queued")
    else:
        age = _age_seconds(row.get("updated_at"), now)
        if age is not None and age < CLAIM_LEASE_SECONDS:
            return None
        query = query.eq("status", "running")
        if row.get("updated_at"):
            query = query.eq("updated_at", row["updated_at"])
    claimed = query.select("*").execute()
    error = getattr(claimed, "error", None)
    if error:
        raise RuntimeError(f"Failed to claim job: {error}")
    rows = cast(list[dict[str, Any]], claimed.data or [])
    if not rows:
        logger.info("Job %s was claimed by another worker", job_id)
        return None
    return _job(rows[0])


def _finish_running(job_id: str, values: dict[str, Any], action: str) -> bool:
    """Apply a final state to a job that is still `running`. `False` if it was not."""
    result = (
        get_supabase_admin()
        .table("jobs")
        .update({**values, "updated_at": datetime.now(UTC).isoformat()})
        .eq("id", job_id)
        .eq("status", "running")
        .select("id")
        .execute()
    )
    error = getattr(result, "error", None)
    if error:
        raise RuntimeError(f"Failed to {action}: {error}")
    if not result.data:
        logger.warning("Job %s was not running; skipped %s", job_id, action)
        return False
    return True


def finish_job(job_id: str, result: dict[str, Any]) -> bool:
    """Store a successful result. Does nothing if the job is no longer `running`."""
    return _finish_running(
        job_id, {"status": "succeeded", "result": result, "error": ""}, "finish job"
    )


def fail_job(job_id: str, error: str) -> bool:
    """Mark a job failed without retrying paid pipeline work.

    Does nothing if the job is no longer `running`.
    """
    return _finish_running(job_id, {"status": "failed", "error": error}, "fail job")
