import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from lab.fleet.model import (
    Assignment,
    FleetMode,
    FleetRuntime,
    FleetSpec,
    FleetState,
    FleetTask,
    LiveLatency,
    LiveRuntime,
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


# -- multi-provider (Task 2): old state and specs load, new fields are neutral at their defaults

REPO = Path(__file__).resolve().parents[1]
#: The committed run directories written by ``feat/vast-fleet`` (int ids, ``vast_machine_id``,
#: a spec without ``providers``).
OLD_SNAPSHOTS = sorted((REPO / "research" / "18-vast-fleet").rglob("fleet_state.json"))


def test_old_state_snapshot_loads():
    """Review Focus 2: every committed ``fleet_state.json`` still validates; its machines are
    Vast's with their int host under the new name; a dump writes ``host_id`` and loads back
    equal; and its sibling spec still digests to the state's ``spec_digest`` (what the loop's
    restart and the priors backfill check)."""
    assert len(OLD_SNAPSHOTS) >= 8, OLD_SNAPSHOTS
    for path in OLD_SNAPSHOTS:
        raw = json.loads(path.read_text())
        st = FleetState.model_validate(raw)
        assert st.machines, path
        for key, m in st.machines.items():
            assert m.provider == "vast", (path, key)
            assert type(m.host_id) is int, (path, key)
            assert m.host_id == raw["machines"][key]["vast_machine_id"], (path, key)
            assert type(m.offer_id) is int and type(m.instance_id) in (int, type(None))
            assert m.billing_tail_s is None and m.boot_allowance_s is None
        assert all(type(i) is int for i in st.refused_offer_ids), path
        dumped = json.loads(st.model_dump_json())
        assert all("host_id" in m and "vast_machine_id" not in m
                   for m in dumped["machines"].values()), path
        assert FleetState.model_validate_json(st.model_dump_json()) == st, path
        spec_path = path.parent / "fleet_spec.json"
        if spec_path.exists():
            spec = FleetSpec.model_validate_json(spec_path.read_text())
            assert (spec.providers, spec.salad_priority) == (["vast"], "batch")
            assert spec.digest() == st.spec_digest, path


def _old_spec(**kw: object) -> FleetSpec:
    """A spec with fields that existed before the multi-provider work only."""
    base: dict[str, object] = dict(
        run_id="20261217-120000-a1b2c3", project="laboratory", command="python experiments/x.py",
        tasks=[FleetTask(task_id=f"t{i}", overrides=[f"seed={i}"], seed=i, cycles=100.0)
               for i in range(3)],
        budget_usd=8.0, mode=FleetMode.optimize, accelerators=["RTX_4090", "RTX 3090"],
        max_machines=6, image="img", cycles_metric="cycles",
    )
    base.update(kw)
    return FleetSpec(**base)  # type: ignore[arg-type]


def test_spec_digest_unchanged_by_new_defaults():
    """``providers`` and ``salad_priority`` are left out of the digest while at their defaults,
    so a spec written before them digests as it did (literal captured from the code before
    they existed, commit 5434bf0); set to anything else, they change it."""
    old = _old_spec()
    assert old.digest() == "2a85ba469c38cd109102c867a66a18c0e1f16192f59effb7040b9312f12b30c2"
    assert (old.providers, old.salad_priority) == (["vast"], "batch")
    assert _old_spec(providers=["vast"], salad_priority="batch").digest() == old.digest()
    assert _old_spec(providers=["vast", "salad"]).digest() != old.digest()
    assert _old_spec(salad_priority="high").digest() != old.digest()
    with pytest.raises(ValidationError):
        _old_spec(salad_priority="urgent")


def test_machine_tail_override():
    """A machine whose provider keeps billing longer than the spec's tail carries its own
    (``billing_tail_s``, written at the rent from the provider's traits): it is charged that
    after it ends -- in its spend, what it commits, and the state's totals. ``None`` is the
    spec's tail, as for every Vast machine."""
    own = machine("m01", offer=0.30, billed=0.30, hours=2.0).model_copy(
        update={"provider": "salad", "host_id": None, "billing_tail_s": 1860.0})
    spec_s = machine("m02", offer=0.30, billed=0.30, hours=2.0)
    assert spec_s.billing_tail_s is None
    later = T0 + timedelta(hours=9)
    assert own.spent_usd(later, billing_tail_s=600) == pytest.approx(0.30 * (2.0 + 1860 / 3600))
    assert own.committed_usd(later, billing_tail_s=600) == pytest.approx(
        0.30 * (2.0 + 1860 / 3600))
    assert spec_s.spent_usd(later, billing_tail_s=600) == pytest.approx(0.30 * (2.0 + 600 / 3600))
    st = FleetState(spec_digest="d", machines={"m01": own, "m02": spec_s})
    assert st.spent_usd(later, billing_tail_s=600) == pytest.approx(
        0.30 * (2.0 + 1860 / 3600) + 0.30 * (2.0 + 600 / 3600))
    # a live one past its deadline commits what deleting it now costs: its own tail too
    live = machine("m03", offer=0.30, billed=0.30, ended=False, slice_usd=0.1).model_copy(
        update={"billing_tail_s": 1860.0, "overran_at": T0 + timedelta(hours=1)})
    assert live.committed_usd(T0 + timedelta(hours=1), billing_tail_s=600) == pytest.approx(
        0.30 * (1.0 + 1860 / 3600))


def test_machine_record_host_id_and_its_old_name():
    """``vast_machine_id`` (state written by ``feat/vast-fleet``) loads as ``host_id``; the
    record is written as ``host_id``. Ids keep their native type: Vast's ints, the other
    providers' prefixed strings; a host may be unknown (a provider that sells by type)."""
    old = machine()
    assert (old.host_id, old.provider) == (3, "vast")
    assert "vast_machine_id" not in old.model_dump() and old.model_dump()["host_id"] == 3
    salad = MachineRecord.model_validate({
        **old.model_dump(mode="json"), "provider": "salad", "instance_id": "salad:lab-x-m01",
        "offer_id": "salad:uuid:batch@1734700000#1", "host_id": None,
    })
    again = MachineRecord.model_validate_json(salad.model_dump_json())
    assert (again.instance_id, again.offer_id, again.host_id) == (
        "salad:lab-x-m01", "salad:uuid:batch@1734700000#1", None)


def test_status_may_name_its_gpu():
    """A worker may report the GPU it runs on (``gpu_name``, optional: older workers send
    none)."""
    base = dict(machine_key="m01", seq_seen=1, phase="idle", heartbeat_at=T0)
    assert MachineStatus.model_validate(base).gpu_name is None
    assert MachineStatus.model_validate({**base, "gpu_name": "RTX 4090"}).gpu_name == "RTX 4090"


# --- live runs -------------------------------------------------------------------------------

# The digest of _spec_kwargs() computed on the commit before the live fields existed.
PINNED_DIGEST = "9a9ceccce02027b43328744e78141859a05abc9a0c4344408ab668a75182dc73"


def _spec(**over):
    return FleetSpec(**{**_spec_kwargs(), **over})


def _assignment(**over):
    kw = dict(seq=1, action="idle", bundle_url="https://b", command="python x.py",
              uv_project=".", loop_heartbeat_at=T0, deadline_at=T0 + timedelta(minutes=5))
    return Assignment(**{**kw, **over})


def test_static_spec_digest_unchanged():
    assert _spec().digest() == PINNED_DIGEST


def test_live_spec_digest_differs():
    ref = "experiments/powchain/referee.py:referee"
    assert _spec(referee=ref).digest() != _spec().digest()
    assert _spec(live_poll_s=5.0).digest() != _spec().digest()


def test_live_poll_bounds():
    with pytest.raises(ValidationError):
        _spec(live_poll_s=0.5)
    with pytest.raises(ValidationError):
        _spec(live_poll_s=61)
    assert _spec(live_poll_s=1.0).live_poll_s == 1.0 and _spec(live_poll_s=60).live_poll_s == 60


def test_static_assignment_has_no_live_fields():
    assert not any(k.startswith("live_") for k in json.loads(_assignment().model_dump_json()))


def test_live_assignment_round_trips():
    a = _assignment(live_state_url="u1", live_outbox_put_url="u2", live_poll_s=2.0)
    dumped = json.loads(a.model_dump_json())
    assert (dumped["live_state_url"], dumped["live_outbox_put_url"], dumped["live_poll_s"]) == (
        "u1", "u2", 2.0)
    assert Assignment.model_validate_json(a.model_dump_json()) == a


def test_fleet_runtime_omits_live_when_none_and_shows_it_when_set():
    assert "live" not in json.loads(FleetRuntime().model_dump_json())
    assert "live" not in FleetRuntime().model_dump(mode="json")
    rt = FleetRuntime(live=LiveRuntime(version=3, messages=2, done=True, reason="solved",
                                       down_s=LiveLatency(n=1, median_s=0.5, max_s=0.5)))
    dumped = json.loads(rt.model_dump_json())
    assert dumped["live"]["version"] == 3 and dumped["live"]["down_s"]["n"] == 1
    assert dumped["live"]["up_s"] == {"n": 0, "median_s": None, "max_s": None}
    assert FleetRuntime.model_validate_json(rt.model_dump_json()) == rt
