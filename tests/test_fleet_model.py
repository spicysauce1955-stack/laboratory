import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from lab.fleet.model import (
    Assignment,
    FleetMode,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskRecord,
    TaskState,
    UNSEEN_DPH_FACTOR,
)

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def machine(key="m01", *, offer=0.30, billed=None, hours=2.0, ended=True, slice_usd=1.0):
    return MachineRecord(
        key=key, instance_id=1, offer_id=2, vast_machine_id=3, gpu_name="RTX_4090",
        offer_dph=offer, billed_dph=billed, rented_at=T0,
        ready_at=None, ended_at=T0 + timedelta(hours=hours) if ended else None,
        end_reason=None, slice_usd=slice_usd, deadline_at=T0 + timedelta(hours=3),
        phase=MachinePhase.ended if ended else MachinePhase.running,
    )


def test_spent_uses_billed_dph_over_offer():
    # Updated for ruling R10 (Task 5): spent/committed take the billing tail explicitly, so a
    # caller cannot leave it out by accident. With a zero tail the original numbers still hold.
    m = machine(offer=0.30, billed=0.45, hours=2.0)
    assert m.spent_usd(T0 + timedelta(hours=9), billing_tail_s=0) == pytest.approx(0.90)
    assert machine(offer=0.30, billed=0.30).spent_usd(T0, billing_tail_s=0) == pytest.approx(0.60)
    assert m.dph == 0.45 and machine(offer=0.30, billed=0.30).dph == 0.30
    # A billed reading of 0 is a misread, never a free machine: money counts as if unseen (R39).
    assert machine(offer=0.30, billed=0.0).dph == pytest.approx(0.30 * UNSEEN_DPH_FACTOR)


def test_unseen_billing_is_priced_at_offer_times_factor():
    """R39: until a listing shows a machine's billed dph, its money -- spend, tail, and so what
    an ended one commits -- is counted at the offer's price x 1.10. Once seen, the billed price
    is used as is, below that or above it."""
    assert UNSEEN_DPH_FACTOR == 1.10
    unseen = machine(offer=0.30, billed=None, hours=2.0)
    assert unseen.dph == pytest.approx(0.33)
    assert unseen.spent_usd(T0, billing_tail_s=600) == pytest.approx(0.33 * (2.0 + 600 / 3600))
    assert unseen.committed_usd(T0, billing_tail_s=600) == pytest.approx(
        0.33 * (2.0 + 600 / 3600))
    live = machine(offer=0.30, billed=None, ended=False)
    assert live.spent_usd(T0 + timedelta(hours=1), billing_tail_s=600) == pytest.approx(0.33)
    assert machine(offer=0.30, billed=0.30).dph == 0.30  # seen: billed exactly the offer
    assert machine(offer=0.30, billed=0.40).dph == 0.40  # seen above the factor: as is


def test_ended_machine_spend_includes_billing_tail():
    """R10: Vast keeps billing 1-4.3 min after a rental is deleted; an ended machine's spend (and
    so what it commits) includes the reserved tail. A live machine counts up to now only."""
    m = machine(offer=0.30, billed=0.45, hours=2.0)
    assert m.spent_usd(T0 + timedelta(hours=9), billing_tail_s=300) == pytest.approx(
        0.45 * (2.0 + 300 / 3600))
    assert m.committed_usd(T0 + timedelta(hours=9), billing_tail_s=300) == pytest.approx(
        0.45 * (2.0 + 300 / 3600))
    live = machine(offer=0.30, billed=0.30, ended=False, slice_usd=1.0)
    assert live.spent_usd(T0 + timedelta(hours=1), billing_tail_s=300) == pytest.approx(0.30)
    assert live.committed_usd(T0 + timedelta(hours=1), billing_tail_s=300) == 1.0


def test_committed_never_counts_ended_slice():
    st = FleetState(
        spec_digest="d",
        machines={
            "m01": machine("m01", offer=0.5, billed=0.5, hours=1.0, ended=True, slice_usd=5.0),
            "m02": machine("m02", offer=0.5, billed=0.5, ended=False, slice_usd=2.0),
        },
        tasks={}, next_machine_index=3, stopped_reason=None,
    )
    now = T0 + timedelta(hours=1)
    assert st.committed_usd(now, billing_tail_s=0) == pytest.approx(0.5 + 2.0)
    assert st.spent_usd(now, billing_tail_s=0) == pytest.approx(0.5 + 0.5)
    # R10: the ended machine also commits its billing tail; the live one its slice.
    assert st.committed_usd(now, billing_tail_s=300) == pytest.approx(0.5 * (1 + 300 / 3600) + 2.0)
    assert st.spent_usd(now, billing_tail_s=300) == pytest.approx(0.5 * (1 + 300 / 3600) + 0.5)


def test_verified_cycles():
    st = FleetState(
        spec_digest="d", machines={}, next_machine_index=1, stopped_reason=None,
        tasks={"a": TaskRecord(task_id="a", state=TaskState.verified, attempts=[])},
    )
    assert st.verified_cycles() == 0.0


def test_wire_models_refuse_unknown_fields():
    now = T0
    with pytest.raises(ValidationError):
        MachineStatus(
            machine_key="m01", seq_seen=1, phase="idle", task_id=None, attempt=None,
            cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=now,
            error=None, surprise=1,
        )
    with pytest.raises(ValidationError):
        Assignment(
            seq=1, action="idle", task=None, attempt=None, result_tar_put_url=None,
            result_json_put_url=None, bundle_url="u", command="c", uv_project=".",
            cycles_metric=None, task_timeout_s=None, loop_heartbeat_at=now,
            deadline_at=now, extra_field=1,
        )
    with pytest.raises(ValidationError):
        ResultRecord(
            task_id="t", attempt=1, machine_key="m", exit_code=0, cycles=1.0, started_at=now,
            ended_at=now, files={}, self_check="none", nope=1,
        )
    with pytest.raises(ValidationError):
        FleetSpec(**_spec_kwargs(), nope=1)


def _spec_kwargs():
    return dict(
        run_id="r", project="p", command="c", tasks=[FleetTask(task_id="t", overrides=[], seed=0,
                                                              cycles=1.0)],
        budget_usd=8.0, mode=FleetMode.fixed, accelerators=None, machines=2, image="img",
        cycles_metric=None, task_timeout_s=None, verifier=None,
    )


def test_spec_defaults_and_digest():
    s = FleetSpec(**_spec_kwargs())
    assert (s.max_machines, s.reserve_frac, s.lease_s, s.deadman_s, s.max_run_s) == (
        20, 0.10, 300, 600, 601200)
    # R10, R37: 10 min reserved for Vast's post-delete billing (366 s was measured)
    assert s.billing_tail_s == 600
    assert s.digest() == FleetSpec(**_spec_kwargs()).digest()
    assert s.digest() != s.model_copy(update={"budget_usd": 9.0}).digest()


def test_fleet_imports_without_extra():
    code = (
        "import sys\n"
        "for n in ('boto3','botocore','vastai','vastai_sdk'): sys.modules[n]=None\n"
        "import lab.fleet.model, lab.fleet.coord, lab.models\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_manifest_fleet_field_defaults_none():
    from lab.models import JobManifest

    assert JobManifest.model_fields["fleet"].default is None


def test_slice_must_outlast_two_destroy_leads():
    """Task 8 ride-along (c): a box is extended when less than ``slice_s / 2`` of its slice is
    left and destroyed when less than the destroy lead (2 ticks) is. With ``slice_s`` under two
    leads the destroy point comes first and no box is ever extended: refused at the spec."""
    with pytest.raises(ValidationError, match="slice_s"):
        FleetSpec(**_spec_kwargs(), slice_s=119, tick_s=30)
    assert FleetSpec(**_spec_kwargs(), slice_s=120, tick_s=30).slice_s == 120
    with pytest.raises(ValidationError, match="slice_s"):
        FleetSpec(**_spec_kwargs(), tick_s=301)  # the default 1200 s slice vs a 602 s lead
