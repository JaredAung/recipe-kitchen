"""Scale the ECS worker service with the depth of the jobs queue.

Runs once a minute from EventBridge. It reads the queue directly, which is
current, unlike the CloudWatch SQS metric that the old alarms used.

- Scale out: backlog (waiting, in flight and delayed) divided by `JOBS_PER_WORKER`,
  rounded up and capped at `MAX_WORKERS`. Setting a desired count is idempotent, so
  overlapping ticks cannot launch extra tasks.
- Scale in: only to 0, and only after the queue has been empty for `IDLE_SECONDS`.
  Lowering the count while others are busy would let ECS stop a task mid-job, so
  the fleet never shrinks partway.
"""

from __future__ import annotations

import logging
import math
import os
import time
from typing import Any

import boto3

logging.getLogger().setLevel(logging.INFO)
logger = logging.getLogger(__name__)

_COUNTS = (
    "ApproximateNumberOfMessages",
    "ApproximateNumberOfMessagesNotVisible",
    "ApproximateNumberOfMessagesDelayed",
)


def _sqs() -> Any:
    return boto3.client("sqs")


def _ecs() -> Any:
    return boto3.client("ecs")


def _ssm() -> Any:
    return boto3.client("ssm")


def _backlog() -> int:
    """Messages waiting, being processed, or delayed. Zero means the worker is idle."""
    attributes = _sqs().get_queue_attributes(
        QueueUrl=os.environ["QUEUE_URL"], AttributeNames=list(_COUNTS)
    )["Attributes"]
    return sum(int(attributes.get(name, 0)) for name in _COUNTS)


def _desired_count() -> int:
    response = _ecs().describe_services(
        cluster=os.environ["CLUSTER"], services=[os.environ["SERVICE"]]
    )
    services = response.get("services") or []
    if not services:
        raise RuntimeError(f"ECS service {os.environ['SERVICE']} not found")
    return int(services[0]["desiredCount"])


def _set_desired_count(count: int) -> None:
    _ecs().update_service(
        cluster=os.environ["CLUSTER"], service=os.environ["SERVICE"], desiredCount=count
    )


def _last_busy() -> int:
    value = _ssm().get_parameter(Name=os.environ["LAST_BUSY_PARAM"])["Parameter"]["Value"]
    return int(value)


def _mark_busy(now: int) -> None:
    _ssm().put_parameter(
        Name=os.environ["LAST_BUSY_PARAM"], Value=str(now), Type="String", Overwrite=True
    )


def _target_workers(backlog: int) -> int:
    """Workers needed for `backlog` jobs, between 1 and `MAX_WORKERS`."""
    wanted = math.ceil(backlog / int(os.environ["JOBS_PER_WORKER"]))
    return max(1, min(int(os.environ["MAX_WORKERS"]), wanted))


def handler(event: object, context: object) -> dict[str, Any]:
    """Grow the worker fleet for new work; stop it after `IDLE_SECONDS` without any."""
    now = int(time.time())
    backlog = _backlog()
    desired = _desired_count()

    if backlog > 0:
        _mark_busy(now)
        target = _target_workers(backlog)
        if target > desired:
            _set_desired_count(target)
            logger.info("Backlog %s: scaling workers %s -> %s", backlog, desired, target)
            return {"action": "scaled-out", "backlog": backlog, "workers": target}
        return {"action": "busy", "backlog": backlog, "workers": desired}

    if desired > 0:
        idle_for = now - _last_busy()
        if idle_for >= int(os.environ["IDLE_SECONDS"]):
            _set_desired_count(0)
            logger.info("Idle for %ss: stopping all workers", idle_for)
            return {"action": "stopped", "idle_seconds": idle_for}
        return {"action": "idle-grace", "idle_seconds": idle_for, "workers": desired}

    return {"action": "asleep"}
