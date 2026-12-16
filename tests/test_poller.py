import importlib.util
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

POLLER = Path(__file__).resolve().parents[1] / "infra" / "poller" / "handler.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("poller_handler", POLLER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeAws:
    """Records ECS and SSM calls and serves canned queue and service state."""

    def __init__(self, *, backlog: int, desired: int, last_busy: int = 0) -> None:
        self.counts = {
            "ApproximateNumberOfMessages": str(backlog),
            "ApproximateNumberOfMessagesNotVisible": "0",
            "ApproximateNumberOfMessagesDelayed": "0",
        }
        self.desired = desired
        self.last_busy = last_busy
        self.updates: list[int] = []

    def get_queue_attributes(self, **_: Any) -> dict[str, Any]:
        return {"Attributes": self.counts}

    def describe_services(self, **_: Any) -> dict[str, Any]:
        return {"services": [{"desiredCount": self.desired}]}

    def update_service(self, *, desiredCount: int, **_: Any) -> None:
        self.updates.append(desiredCount)

    def get_parameter(self, **_: Any) -> dict[str, Any]:
        return {"Parameter": {"Value": str(self.last_busy)}}

    def put_parameter(self, *, Value: str, **_: Any) -> None:
        self.last_busy = int(Value)


@pytest.fixture
def poller(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for name, value in {
        "QUEUE_URL": "https://sqs.example/queue",
        "CLUSTER": "cluster",
        "SERVICE": "service",
        "IDLE_SECONDS": "900",
        "MAX_WORKERS": "3",
        "JOBS_PER_WORKER": "1",
        "LAST_BUSY_PARAM": "/param",
    }.items():
        monkeypatch.setenv(name, value)
    return _load()


def _use(poller: ModuleType, monkeypatch: pytest.MonkeyPatch, fake: FakeAws) -> None:
    monkeypatch.setattr(poller, "_sqs", lambda: fake)
    monkeypatch.setattr(poller, "_ecs", lambda: fake)
    monkeypatch.setattr(poller, "_ssm", lambda: fake)


def test_starts_worker_when_work_arrives(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=1, desired=0)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "scaled-out"
    assert fake.updates == [1]
    assert fake.last_busy > 0


def test_in_flight_messages_count_as_work(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=0, desired=1, last_busy=int(time.time()) - 5000)
    fake.counts["ApproximateNumberOfMessagesNotVisible"] = "1"
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "busy"
    assert fake.updates == []


def test_does_not_start_a_running_worker_twice(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=1, desired=1)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "busy"
    assert fake.updates == []


def test_keeps_worker_during_idle_grace(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=0, desired=1, last_busy=int(time.time()) - 60)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "idle-grace"
    assert fake.updates == []


def test_stops_worker_after_idle_period(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=0, desired=1, last_busy=int(time.time()) - 901)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "stopped"
    assert fake.updates == [0]


def test_does_nothing_when_asleep_and_queue_empty(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=0, desired=0)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "asleep"
    assert fake.updates == []


def test_scales_out_with_backlog_up_to_the_cap(poller: ModuleType, monkeypatch) -> None:
    fake = FakeAws(backlog=2, desired=1)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "scaled-out"
    assert fake.updates == [2]

    capped = FakeAws(backlog=50, desired=1)
    _use(poller, monkeypatch, capped)
    poller.handler({}, None)
    assert capped.updates == [3]


def test_never_scales_in_while_there_is_work(poller: ModuleType, monkeypatch) -> None:
    # Two jobs left on three workers: keep all three rather than risk stopping a busy one.
    fake = FakeAws(backlog=2, desired=3)
    _use(poller, monkeypatch, fake)
    assert poller.handler({}, None)["action"] == "busy"
    assert fake.updates == []


def test_jobs_per_worker_batches_the_backlog(poller: ModuleType, monkeypatch) -> None:
    monkeypatch.setenv("JOBS_PER_WORKER", "2")
    fake = FakeAws(backlog=3, desired=0)
    _use(poller, monkeypatch, fake)
    poller.handler({}, None)
    assert fake.updates == [2]
