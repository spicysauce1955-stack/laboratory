"""A controller on a temporary volume against :class:`~fakes.fake_kube.FakeKube`: the helpers the
controller tests and the simulated cluster (``tests/fakes/ocp_sim.py``) share.

The window of :func:`sched_cm` is 20:00-08:00 UTC with a 600 s grace and GPU cap H100=4.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fakes.fake_kube import FakeKube

from lab.openshift.controller import Controller, TickSummary
from lab.openshift.gpus import FAMILY_PRODUCTS, GpuChoice
from lab.openshift.objects import OcpJobSpec, OcpSettings, segment_job_name
from lab.openshift.state import VolumeStore

JID = "20261202-090000-a1b2c3"
PROJECT = "myproj"
SETTINGS = OcpSettings(namespace="ns1", lab_spec="laboratory @ git+https://x@v0.14.0")
T0 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
OPEN = datetime(2026, 12, 2, 21, 0, tzinfo=UTC)  # inside the 12-02 20:00 -> 12-03 08:00 window
BIG_DISK = 100 << 30
_DEFAULT: Any = object()


def sched_cm(windows: str = "20:00-08:00", caps: str = "H100=4", grace: int = 600) -> dict[str, str]:
    return {"tz": "UTC", "windows": windows, "gpu_caps": caps, "grace_s": str(grace)}


def make_spec(jid: str = JID, *, gpus: int = 1, timeout_s: int | None = None, minutes: int = 0,
              expires_days: int = 7, project: str | None = PROJECT) -> OcpJobSpec:
    return OcpJobSpec(
        job_id=jid,
        project=project,
        runs_dir_hash="abcd1234abcd1234",
        command="uv run python train.py",
        gpu=GpuChoice("H100", FAMILY_PRODUCTS["H100"], gpus),
        timeout_s=timeout_s,
        expires_at=T0 + timedelta(days=expires_days),
        submitted_at=T0 + timedelta(minutes=minutes),
        lab_version="0.14.0",
    )


def submit(store: VolumeStore, jid: str = JID, **kw: Any) -> None:
    store.put_bundle(jid, b"code bundle")
    store.put_spec(make_spec(jid, **kw))


def seg_name(jid: str, n: int) -> str:
    return segment_job_name(jid, n, PROJECT)


def record_segment(store: VolumeStore, jid: str, segment: int, outcome: str, *,
                   started: datetime, ended: datetime, entry_started: Any = _DEFAULT,
                   exit_code: int | None = None, saved: bool = False, ckpt_bytes: int = 0,
                   run_seconds: float | None = None, disk_full: bool = False,
                   extra: dict[str, Any] | None = None) -> None:
    """Append the one line the pod wrapper writes at the end of a segment."""
    entry = started + timedelta(seconds=60) if entry_started is _DEFAULT else entry_started
    if run_seconds is None:
        run_seconds = 0.0 if entry is None else (ended - entry).total_seconds()
    line = {
        "segment": segment,
        "started_at": started.isoformat(),
        "entry_started_at": None if entry is None else entry.isoformat(),
        "ended_at": ended.isoformat(),
        "outcome": outcome,
        "exit_code": exit_code,
        "saved_checkpoint": saved,
        "checkpoint_bytes": ckpt_bytes,
        "run_seconds": run_seconds,
        "disk_full": disk_full,
        **(extra or {}),
    }
    with (store.job_dir(jid) / "segments.jsonl").open("a") as f:
        f.write(json.dumps(line) + "\n")


@dataclass
class World:
    store: VolumeStore
    kube: FakeKube
    c: Controller

    def tick(self, now: datetime) -> TickSummary:
        return self.c.tick(now)

    def rec(self, jid: str = JID):  # type: ignore[no-untyped-def]
        return self.store.record(jid)

    def start_running(self, jid: str = JID, at: datetime = OPEN, segment: int = 1) -> str:
        s = self.tick(at)
        assert jid in s.started, s
        name = seg_name(jid, segment)
        self.kube.set_phase(name, "running")
        return name

    def end_segment(self, jid: str, segment: int, outcome: str, *, at: datetime,
                    started: datetime, **kw: Any) -> TickSummary:
        """The wrapper records ``outcome`` and the pod exits; the controller ticks at ``at``."""
        name = seg_name(jid, segment)
        record_segment(self.store, jid, segment, outcome, started=started,
                       ended=at - timedelta(seconds=30), **kw)
        self.kube.set_phase(name, "succeeded" if outcome == "finished" else "failed")
        return self.tick(at)


def make_world(root: Path, kube: FakeKube | None = None, *, settings: OcpSettings = SETTINGS,
               store: VolumeStore | None = None, **ctl_kw: Any) -> World:
    store = store or VolumeStore(root / "lab-data")
    store.free_bytes = lambda: BIG_DISK  # type: ignore[method-assign]
    kube = kube or FakeKube(configmaps={"lab-schedule": sched_cm(), "lab-cancel": {}})
    ctl_kw.setdefault("release_wait_s", 0.0)
    ctl_kw.setdefault("release_poll_s", 0.0)
    # The controller re-reads the clock before a create as the tick's now plus the tick's run
    # time so far (I2); frozen here, so a tick takes no time and times are exact.
    ctl_kw.setdefault("monotonic", lambda: 0.0)
    return World(store, kube, Controller(store, kube, settings, **ctl_kw))
