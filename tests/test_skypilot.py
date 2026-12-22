import os
import subprocess
import time
from pathlib import Path

import pytest
from helpers import make_manifest

import lab.backends.skypilot as skypilot_mod
from lab.backends.skypilot import (
    TIMEOUT_SENTINEL,
    ProvisionTimeout,
    build_run_script,
    build_setup_script,
    build_task,
    cluster_name_for,
    map_job_status,
    promote_timeout,
    provision_with_watchdog,
    robust_teardown,
    tear_down_and_record,
    vast_balance,
    vast_hourly_for_cluster,
)
from lab.models import JobState
from lab.sky_runner import provision_failure_reason
from lab.store import JobStore


def test_map_job_status():
    assert map_job_status("SUCCEEDED") == JobState.succeeded
    assert map_job_status("RUNNING") == JobState.running
    assert map_job_status("PENDING") == JobState.queued
    assert map_job_status("SETTING_UP") == JobState.queued
    assert map_job_status("FAILED_SETUP") == JobState.failed
    assert map_job_status("CANCELLED") == JobState.cancelled
    assert map_job_status("WAT") == JobState.failed  # unknown -> fail-loud


def test_cluster_name_for():
    # The name now carries the owning project too (see tests/test_cluster_identity.py); pin the
    # job-id half here by parsing it back rather than by restating the whole format twice.
    from lab.backends.skypilot import parse_cluster_name

    name = cluster_name_for("20260527-114219-c8e4e5", project="laboratory")
    assert name == "lab-laboratory-20260527-114219-c8e4e5"
    assert parse_cluster_name(name).job_id == "20260527-114219-c8e4e5"
    assert cluster_name_for("Weird_Name!!", project="laboratory") == "lab-laboratory-weird-name"
    long = cluster_name_for("x" * 100, project="laboratory")
    assert long.startswith("lab-") and len(long) <= 60


def test_build_scripts_and_timeout():
    # The setup script now also arms the boot-phase watchdog, so it needs the manifest whose
    # cap it is bounding (tests/test_boot_watchdog.py owns that behaviour).
    setup = build_setup_script(make_manifest("j0", "python x.py", timeout="30m"))
    assert "uv sync --frozen" in setup and "astral.sh/uv/install" in setup
    assert "--no-default-groups" in setup

    m = make_manifest("j1", "python experiments/example_capacity.py", timeout="30m")
    run = build_run_script(m)
    # The wall-clock cap is enforced on the instance by GNU `timeout` (§6, LAB-BUGS §1).
    assert "timeout --kill-after" in run
    assert "python experiments/example_capacity.py" in run
    assert "source .venv/bin/activate" in run
    # No timeout scaffolding when there is no cap.
    bare = build_run_script(make_manifest("j2", "python x.py"))
    assert "timeout --kill-after" not in bare and "poweroff" not in bare
    assert "python x.py" in bare


def test_run_script_timeout_and_sentinel():
    run = build_run_script(make_manifest("j", "python x.py", timeout="30m"))
    grace = skypilot_mod.TIMEOUT_KILL_GRACE_S
    # `timeout` enforces a 30m wall and escalates TERM->KILL after the grace.
    assert f"timeout --kill-after={grace}s 1800s bash -c" in run
    # 124 (TERM on timeout) / 137 (KILL after grace) both mean "capped" -> drop the sentinel
    # so promote_timeout relabels failed -> timed_out.
    assert '"$rc" = 124' in run and '"$rc" = 137' in run
    assert TIMEOUT_SENTINEL in run


def test_timeout_wrap_actually_kills_term_ignoring_tree(tmp_path, monkeypatch):
    """Behavioural regression for LAB-BUGS §1: a wall-heavy child that *ignores* SIGTERM (the
    tempotron b=1 online loop) must still be force-killed at the cap, not run for hours."""
    monkeypatch.setattr(skypilot_mod, "REMOTE_RUN_DIR", str(tmp_path))
    monkeypatch.setattr(skypilot_mod, "TIMEOUT_KILL_GRACE_S", 1)
    # Child traps (ignores) TERM and would run 30s; records its PID so we can prove it died.
    cmd = f'trap "" TERM; echo $$ > {tmp_path}/child.pid; sleep 30'
    script = "\n".join(skypilot_mod._wall_clock_wrap(cmd, wall=2)) + "\n"

    start = time.time()
    rc = subprocess.run(["bash", "-c", script]).returncode
    elapsed = time.time() - start

    assert elapsed < 10, f"cap did not hold — ran {elapsed:.1f}s (the runaway bug)"
    assert rc in (124, 137)  # timed out (TERM) / escalated (KILL)
    assert (tmp_path / TIMEOUT_SENTINEL).exists()  # sentinel dropped -> promote_timeout
    pid = int((tmp_path / "child.pid").read_text().strip())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # the TERM-ignoring tree was force-killed, not orphaned


def test_run_script_self_destruct_watchdog():
    run = build_run_script(make_manifest("j", "python x.py", timeout="30m"))
    margin = skypilot_mod.SELF_DESTRUCT_MARGIN_S
    assert f"sleep {1800 + margin}" in run  # poweroff at wall + margin
    assert "poweroff" in run
    assert "nohup setsid bash -c" in run  # detached, survives the supervisor


def test_promote_timeout(tmp_path):
    assert promote_timeout(JobState.failed, tmp_path) == JobState.failed
    (tmp_path / TIMEOUT_SENTINEL).touch()
    assert promote_timeout(JobState.failed, tmp_path) == JobState.timed_out
    # only a failed run is promoted
    assert promote_timeout(JobState.succeeded, tmp_path) == JobState.succeeded


def test_build_task_fields(tmp_path: Path):
    pytest.importorskip("sky")  # build_task needs the optional `skypilot` extra
    m = make_manifest("j1", "python run.py", seed=5)
    task = build_task(m, workdir=tmp_path)
    assert task.envs["LAB_RUN_ID"] == "j1"
    assert task.envs["LAB_SEED"] == "5"
    assert task.envs["LAB_RUN_DIR"]
    assert "run.py" in task.run
    assert "uv sync" in task.setup

    # accelerators flow through to the Resources (required for Vast)
    gpu_task = build_task(make_manifest("j2", "python r.py", accelerators="T4:1"), workdir=tmp_path)
    res = next(iter(gpu_task.resources))
    assert "T4" in str(res.accelerators)


# ----------------------------------------------------------------------------
# robust_teardown — FR-C2 leak prevention (sky.down retries + vast-sdk fallback)
# ----------------------------------------------------------------------------


class _FakeSky:
    """Minimal stand-in for the `sky` module. ``down(cluster)`` records the call and returns a
    sentinel "request id"; ``get(req)`` either succeeds or raises depending on ``fail_times``.
    """

    def __init__(self, fail_times: int = 0, exc: type[Exception] = ConnectionError) -> None:
        self.fail_times = fail_times
        self.exc = exc
        self.down_calls: list[str] = []
        self.get_calls: int = 0

    def down(self, cluster: str) -> str:
        self.down_calls.append(cluster)
        return f"req-{len(self.down_calls)}"

    def get(self, req: str) -> None:
        self.get_calls += 1
        if self.get_calls <= self.fail_times:
            raise self.exc(f"transient #{self.get_calls}")


class ApiServerConnectionError(Exception):
    """Matched by type name, as ``lab._skycompat`` does: sky refused before acting (definitive).
    A bare ``ConnectionError`` is a transport error — its outcome is *unknown*, not refused."""


class _FakeVast:
    def __init__(self, instances: list[dict] | None = None) -> None:
        self.instances = instances or []
        self.destroyed: list[int] = []

    def show_instances(self) -> list[dict]:
        return list(self.instances)

    def destroy_instance(self, id: int) -> dict:  # noqa: A002 - mirror real vastai-sdk arg name
        self.destroyed.append(int(id))
        return {"id": id, "destroyed": True}


@pytest.fixture
def _no_sleep(monkeypatch: pytest.MonkeyPatch):
    """Make retries instantaneous in tests."""
    monkeypatch.setattr(skypilot_mod.time, "sleep", lambda _s: None)


def test_robust_teardown_first_attempt_succeeds(_no_sleep):
    sky = _FakeSky(fail_times=0)
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "succeeded"
    assert out["attempts"] == 1
    assert out["vast_fallback_used"] is False
    assert sky.down_calls == ["lab-abc"]


def test_robust_teardown_retries_then_succeeds(_no_sleep):
    sky = _FakeSky(fail_times=3)  # 3 transient errors, then succeeds on the 4th attempt
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "succeeded"
    assert out["attempts"] == 4
    assert out["vast_fallback_used"] is False
    assert out["error"] is None  # no error retained on eventual sky.down success


def test_robust_teardown_falls_back_to_vast_when_sky_exhausted(
    _no_sleep, monkeypatch: pytest.MonkeyPatch
):
    sky = _FakeSky(fail_times=99)  # always fails
    vast = _FakeVast(
        instances=[
            {"id": 7, "label": "sky-lab-abc-xyz"},  # matches cluster -> destroyed
            {"id": 8, "label": "someone-elses"},  # not ours -> left alone
        ]
    )
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: vast)
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "succeeded"  # fallback succeeded
    assert out["vast_fallback_used"] is True
    assert out["vast_destroyed"] == [7]
    assert out["attempts"] == 6  # 1 + 5 retries (cf. TEARDOWN_BACKOFFS)
    assert vast.destroyed == [7]  # only the matching instance was destroyed


class _FakeVastFailingDestroy:
    """Lists rentals fine, but destroying them fails — the rental stays alive and billing."""

    def __init__(self, instances: list[dict], fail_ids: set[int]) -> None:
        self.instances = instances
        self.fail_ids = fail_ids
        self.destroyed: list[int] = []

    def show_instances(self) -> list[dict]:
        return list(self.instances)

    def destroy_instance(self, id: int) -> dict:  # noqa: A002 — mirrors the vastai-sdk arg name
        if int(id) in self.fail_ids:
            raise RuntimeError(f"vast destroy {id} rejected: 400 Bad Request")
        self.destroyed.append(int(id))
        return {"id": id, "destroyed": True}


def test_robust_teardown_vast_reports_failed_when_a_destroy_fails(
    _no_sleep, monkeypatch: pytest.MonkeyPatch
):
    """VAST-LEAK-1: a rental we found and could not destroy is a live, billing box. Reporting it
    as a succeeded teardown writes teardown_status='succeeded' and exits `lab wait` 0 — the same
    false-clean fixed for GCP in the leak-honesty pass. Vast bills the most per hour, so this is
    the worst cloud to be optimistic on."""
    sky = _FakeSky(fail_times=99)
    vast = _FakeVastFailingDestroy(
        instances=[{"id": 7, "label": "sky-lab-abc-xyz"}], fail_ids={7}
    )
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: vast)
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "failed"
    assert "400 Bad Request" in (out["error"] or "")


def test_robust_teardown_vast_partial_destroy_is_failed(
    _no_sleep, monkeypatch: pytest.MonkeyPatch
):
    """One of two rentals destroyed is still a leak — and the survivor must be named."""
    sky = _FakeSky(fail_times=99)
    vast = _FakeVastFailingDestroy(
        instances=[
            {"id": 7, "label": "sky-lab-abc-head"},
            {"id": 9, "label": "sky-lab-abc-worker"},
        ],
        fail_ids={9},
    )
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: vast)
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "failed"
    assert out["vast_destroyed"] == [7]  # report what DID die, still alarm
    assert "9" in (out["error"] or "")


def test_robust_teardown_vast_matching_rental_without_an_id_is_failed(
    _no_sleep, monkeypatch: pytest.MonkeyPatch
):
    """A rental labelled for our cluster but carrying no id can't be destroyed — that is a box we
    know is billing and cannot kill, so it alarms rather than being skipped silently."""
    sky = _FakeSky(fail_times=99)
    vast = _FakeVastFailingDestroy(
        instances=[{"label": "sky-lab-abc-xyz"}], fail_ids=set()  # no "id" key
    )
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: vast)
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "failed"
    assert out["vast_destroyed"] == []


def test_robust_teardown_failed_when_both_sky_and_vast_error(
    _no_sleep, monkeypatch: pytest.MonkeyPatch
):
    # Every sky.down definitively refused, and Vast cannot be asked: nothing can have destroyed
    # the rental. (A transport error here instead is `unknown` — test_teardown_unfinished_is_
    # unknown.py — because the server may have run the destroy.)
    sky = _FakeSky(fail_times=99, exc=ApiServerConnectionError)

    class _BrokenVast:
        def show_instances(self) -> list[dict]:
            raise RuntimeError("vast api down")

    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: _BrokenVast())
    out = robust_teardown(sky, "lab-abc")
    assert out["status"] == "failed"
    assert out["vast_fallback_used"] is True
    assert "sky.down" in out["error"] and "vast-direct" in out["error"]


def test_tear_down_and_record_records_failure_loudly(
    _no_sleep, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A persistent teardown leak must show up in the manifest as teardown_status='failed' and
    an actionable end_reason annotation so `lab status`/`lab wait` can flag it."""
    store = JobStore(tmp_path)
    m = make_manifest("job-1", "python x.py")
    store.create(m)
    store.update_manifest("job-1", end_reason="some prior reason")  # confirm we append, not clobber
    sky = _FakeSky(fail_times=99, exc=ApiServerConnectionError)  # definitive: see the test above

    class _BrokenVast:
        def show_instances(self) -> list[dict]:
            raise RuntimeError("vast api down")

    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: _BrokenVast())
    ok = tear_down_and_record(sky, "lab-job-1", store, "job-1")
    assert ok is False
    persisted = store.read_manifest("job-1")
    assert persisted.teardown_status == "failed"
    assert persisted.end_reason is not None
    assert "TEARDOWN FAILED" in persisted.end_reason
    assert "some prior reason" in persisted.end_reason  # annotation appended, not overwritten


def test_tear_down_and_record_marks_success_when_sky_down_succeeds(_no_sleep, tmp_path: Path):
    store = JobStore(tmp_path)
    store.create(make_manifest("job-2", "python x.py"))
    sky = _FakeSky(fail_times=0)
    ok = tear_down_and_record(sky, "lab-job-2", store, "job-2")
    assert ok is True
    assert store.read_manifest("job-2").teardown_status == "succeeded"


# ----------------------------------------------------------------------------
# provision_with_watchdog — bound the blocking stream_and_get so a dead Vast host
# stuck in "loading" can't hang the supervisor forever (FR-I1 provisioning guard).
# ----------------------------------------------------------------------------


class _FakeLaunchSky:
    """Stand-in for `sky` covering the provisioning surface: ``stream_and_get`` blocks/returns/
    raises per config; ``api_cancel`` records the abort call."""

    def __init__(
        self,
        *,
        sleep_s: float = 0.0,
        raise_exc: Exception | None = None,
        result: tuple = (1, "handle"),
    ) -> None:
        self.sleep_s = sleep_s
        self.raise_exc = raise_exc
        self.result = result
        self.api_cancel_calls: list[object] = []

    def stream_and_get(self, request_id: object) -> tuple:
        if self.sleep_s:
            time.sleep(self.sleep_s)  # real sleep — simulates a host stuck provisioning
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.result

    def api_cancel(self, request_id: object) -> None:
        self.api_cancel_calls.append(request_id)


def test_provision_watchdog_returns_on_fast_launch():
    sky = _FakeLaunchSky(result=(42, "handle"))
    job_id, handle = provision_with_watchdog(sky, "req-1", timeout_s=5.0)
    assert (job_id, handle) == (42, "handle")
    assert sky.api_cancel_calls == []  # healthy launch: never aborted


def test_provision_watchdog_times_out_on_hang():
    sky = _FakeLaunchSky(sleep_s=1.0)  # "host" never finishes provisioning
    with pytest.raises(ProvisionTimeout):
        provision_with_watchdog(sky, "req-2", timeout_s=0.05)
    assert sky.api_cancel_calls == ["req-2"]  # best-effort abort fired


def test_provision_watchdog_reraises_real_error():
    sky = _FakeLaunchSky(raise_exc=RuntimeError("offer disappeared"))
    with pytest.raises(RuntimeError, match="offer disappeared"):
        provision_with_watchdog(sky, "req-3", timeout_s=5.0)
    assert sky.api_cancel_calls == []  # a genuine error is not a timeout abort


# ----------------------------------------------------------------------------
# vast_hourly_for_cluster — bill at the rental's real dph_total, not SkyPilot's
# catalog get_cost() estimate which under-reports Vast prices ~4x (FR-I2).
# ----------------------------------------------------------------------------


def test_vast_hourly_for_cluster_returns_dph_total(monkeypatch: pytest.MonkeyPatch):
    instances = [
        {"id": 1, "label": "sky-lab-abc-xyz", "dph_total": 1.57},  # the rental for our cluster
        {"id": 2, "label": "someone-elses", "dph_total": 9.99},  # unrelated -> ignored
    ]
    monkeypatch.setattr(skypilot_mod, "list_vast_instances", lambda client=None: instances)
    assert vast_hourly_for_cluster("lab-abc") == 1.57


def test_vast_hourly_for_cluster_coerces_string_price(monkeypatch: pytest.MonkeyPatch):
    instances = [{"id": 1, "label": "sky-lab-abc-xyz", "dph_total": "1.57"}]  # API may stringify
    monkeypatch.setattr(skypilot_mod, "list_vast_instances", lambda client=None: instances)
    assert vast_hourly_for_cluster("lab-abc") == 1.57


def test_vast_hourly_for_cluster_none_when_no_match(monkeypatch: pytest.MonkeyPatch):
    instances = [{"id": 1, "label": "other-rental", "dph_total": 1.0}]
    monkeypatch.setattr(skypilot_mod, "list_vast_instances", lambda client=None: instances)
    assert vast_hourly_for_cluster("lab-abc") is None


def test_vast_hourly_for_cluster_none_when_price_missing(monkeypatch: pytest.MonkeyPatch):
    instances = [{"id": 1, "label": "sky-lab-abc-xyz"}]  # matches, but no dph_total field
    monkeypatch.setattr(skypilot_mod, "list_vast_instances", lambda client=None: instances)
    assert vast_hourly_for_cluster("lab-abc") is None


def test_vast_balance_reads_credit(monkeypatch):
    class _V:
        def show_user(self):
            return {"credit": -1.46, "balance": -1.46}

    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: _V())
    assert vast_balance() == -1.46


def test_vast_balance_none_on_error(monkeypatch):
    class _V:
        def show_user(self):
            raise RuntimeError("api down")

    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: _V())
    assert vast_balance() is None


def test_provision_failure_reason_flags_negative_balance(monkeypatch):
    import lab.sky_runner as sr

    monkeypatch.setattr(sr, "vast_balance", lambda: -1.46)
    reason = provision_failure_reason(
        "launch error: Failed to provision all possible resources", "vast"
    )
    assert "balance is $-1.46" in reason and "top up" in reason


def test_provision_failure_reason_keeps_generic_when_funded(monkeypatch):
    import lab.sky_runner as sr

    monkeypatch.setattr(sr, "vast_balance", lambda: 25.0)
    generic = "launch error: Failed to provision all possible resources"
    assert provision_failure_reason(generic, "vast") == generic


def test_provision_failure_reason_keeps_generic_when_balance_unknown(monkeypatch):
    import lab.sky_runner as sr

    monkeypatch.setattr(sr, "vast_balance", lambda: None)
    generic = "launch error: Failed to provision all possible resources"
    assert provision_failure_reason(generic, "vast") == generic


class _SdkLikeVast:
    """vastai-sdk's two listings: ``show_instances`` computes ``time.time() - start_date`` per
    row and so raises ``TypeError`` on a stopped rental (``start_date`` null); the paged v1
    listing returns the rows as they are."""

    def __init__(self, instances: list[dict]) -> None:
        self.instances = instances
        self.destroyed: list[int] = []

    def show_instances(self) -> list[dict]:
        for row in self.instances:
            row["duration"] = time.time() - row["start_date"]  # the SDK's own line
        return list(self.instances)

    def show_instances_v1(self, params: dict) -> dict:
        return {"instances": list(self.instances), "next_token": None}

    def destroy_instance(self, id: int) -> dict:  # noqa: A002 - mirrors the SDK
        self.destroyed.append(int(id))
        return {"id": id, "destroyed": True}


def _stopped_account() -> _SdkLikeVast:
    return _SdkLikeVast([
        {"id": 7, "label": "lab-proj-abc-head", "start_date": 1.0e9, "actual_status": "running"},
        # an outbid bid rental: stopped, start_date null
        {"id": 9, "label": "lab-proj-other-m01", "start_date": None, "actual_status": "exited",
         "cur_state": "stopped"},
    ])


def test_listing_reads_an_account_holding_a_stopped_rental() -> None:
    """I-1: with any stopped rental on the account, the SDK's ``show_instances`` raises, which
    blinded reconcile's Vast pass and made every ``confirm_no_rental`` false. The paged v1
    listing reads it."""
    rows = skypilot_mod.list_vast_instances(client=_stopped_account())
    assert sorted(r["id"] for r in rows) == [7, 9]


def test_vast_fallback_destroys_through_a_stopped_rental(
    _no_sleep, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vast = _stopped_account()
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: vast)
    out = robust_teardown(_FakeSky(fail_times=99), "lab-proj-abc")
    assert out["status"] == "succeeded" and vast.destroyed == [7]


_KEY = "b" * 64


class _KeyLeakingVast(_SdkLikeVast):
    def destroy_instance(self, id: int) -> dict:  # noqa: A002
        raise RuntimeError(f"400 Client Error for url: https://console.vast.ai/api/v0/instances/"
                           f"{id}/?api_key={_KEY}")


def test_vast_destroy_failure_lines_never_carry_the_key(
    _no_sleep, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    vast = _KeyLeakingVast([{"id": 7, "label": "lab-proj-abc-head", "start_date": 1.0e9}])
    destroyed, failures = skypilot_mod._vast_destroy_matching("lab-proj-abc", client=vast)
    assert destroyed == [] and failures and all(_KEY not in f for f in failures)
    assert _KEY not in capsys.readouterr().out


def test_vast_fallback_error_never_carries_the_key(
    _no_sleep, monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Down:
        def show_instances_v1(self, params: dict) -> dict:
            raise RuntimeError(f"500 for url: https://console.vast.ai/api/v1/instances/"
                               f"?api_key={_KEY}")

    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: _Down())
    out = robust_teardown(_FakeSky(fail_times=99), "lab-proj-abc")
    assert out["error"] and _KEY not in out["error"]


def test_listing_spaces_its_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review round 2 (d): outside the fleet loop's spaced client, a paged listing waits >= 2 s
    between page calls (Vast politeness); one page waits nothing."""
    waits: list[float] = []
    clock = [100.0]
    monkeypatch.setattr(skypilot_mod.time, "sleep", lambda s: (waits.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(skypilot_mod.time, "monotonic", lambda: clock[0])

    class _Paged:
        def __init__(self, pages: int) -> None:
            self.pages = pages

        def show_instances_v1(self, params: dict) -> dict:
            i = int(params.get("after_token") or 0)
            nxt = str(i + 1) if i + 1 < self.pages else None
            return {"instances": [{"id": i, "label": "x"}], "next_token": nxt}

    assert len(skypilot_mod.list_vast_instances(client=_Paged(3))) == 3
    assert len(waits) == 2 and all(w >= 2.0 for w in waits)
    waits.clear()
    skypilot_mod.list_vast_instances(client=_Paged(1))
    assert waits == []
