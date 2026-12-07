"""The workload model: pure ids, appends, events, views."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from lab.models import CodeRef
from lab.openshift.gpus import GpuChoice
from lab.openshift.workload.model import (
    RECEIPT_KEYS_MAX,
    WORKLOAD_ID_RE,
    AppendPlan,
    AppendRefused,
    AppendRequest,
    Event,
    ItemsEntry,
    ParamSet,
    WorkloadSpec,
    WorkloadState,
    appended_data,
    apply,
    check_name,
    check_workload_id,
    effective_phase,
    manifest_view,
    new_workload_id,
    plan_append,
    progress,
    status_view,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
WID = "w-20261207-120000-abc123"


def spec(**kw: Any) -> WorkloadSpec:
    base: dict[str, Any] = dict(
        workload_id=WID, runs_dir_hash="h" * 16, command="uv run python w.py",
        gpu=GpuChoice("CPU", (), 0), max_workers=2,
        code=CodeRef(git_commit="a" * 40), lab_version="0.15.0.dev0", created_at=NOW)
    return WorkloadSpec(**(base | kw))


def fresh() -> WorkloadState:
    st = WorkloadState(spec=spec())
    apply(st, Event(seq=1, at=NOW, kind="created"))
    return st


def apply_plan(st: WorkloadState, plan: AppendPlan) -> None:
    apply(st, Event(seq=plan.receipt.seq, at=plan.receipt.accepted_at, kind="appended",
                    data=appended_data(plan)))


def test_names_refuse_slashes_dots_and_empty() -> None:
    for bad in ["", "a/b", "../x", ".hidden", "a b", "x" * 129, "a\x00"]:
        with pytest.raises(ValueError):
            check_name(bad, "group")
    assert check_name("g-01.v2:x@y+z", "group") == "g-01.v2:x@y+z"


def test_workload_id_shape() -> None:
    assert check_workload_id(WID) == WID
    for bad in ["w-2026-1", "20261207-120000-abc123", "w-20261207-120000-ABC123"]:
        with pytest.raises(ValueError):
            check_workload_id(bad)
    assert WORKLOAD_ID_RE.fullmatch(new_workload_id(NOW))


def test_spec_digest_ignores_id_and_time_only() -> None:
    assert spec().digest() == spec(workload_id="w-20261207-120001-000000",
                                   created_at=NOW + timedelta(1)).digest()
    assert spec().digest() != spec(max_workers=3).digest()


def test_spec_digest_ignores_the_laptop_local_diff_path() -> None:
    """I-2: ``code.diff_ref`` is a path on the laptop that embeds the drawn wid, not content: a
    new process draws a new wid, so it must not make the same request a conflict."""
    def dirty(ref: str, commit: str = "a" * 40) -> WorkloadSpec:
        return spec(code=CodeRef(git_commit=commit, git_dirty=True, diff_ref=ref))

    a = dirty("/home/u/.lab/workloads/w-20261207-120000-abc123/code_diff.tar.gz")
    b = dirty("/home/u/.lab/workloads/w-20261207-120005-fff000/code_diff.tar.gz")
    assert a.digest() == b.digest()
    assert a.digest() != spec().digest()  # dirty vs clean still differs
    assert a.digest() != dirty(a.code.diff_ref or "", commit="b" * 40).digest()


def test_append_request_validation() -> None:
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1")  # empty
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", params=[ParamSet(id="p", values={"k": 1}),
                                               ParamSet(id="p", values={"k": 2})])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", items=[ItemsEntry(group="g", params=["p", "p"])])


def test_plan_append_adds_items_in_order_and_reports_new_groups_and_params() -> None:
    st = fresh()
    req = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
                        items=[ItemsEntry(group="g2", params=["p1"]),
                               ItemsEntry(group="g1", params=["p1"])])
    plan = plan_append(st, req, seq=2, at=NOW)
    assert plan.new_items == [("g2", "p1"), ("g1", "p1")]
    assert plan.receipt.groups_new == ["g2", "g1"] and plan.receipt.params_new == ["p1"]
    assert plan.receipt.items_added == 2 and plan.receipt.added == ["g2/p1", "g1/p1"]
    assert plan.receipt.digest == req.digest() and not plan.receipt.replayed


def test_existing_item_is_already_present_not_duplicated() -> None:
    st = fresh()
    r1 = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
                       items=[ItemsEntry(group="g1", params=["p1"])])
    apply_plan(st, plan_append(st, r1, seq=2, at=NOW))
    r2 = AppendRequest(request_id="r2", params=[ParamSet(id="p2", values={"k": 2})],
                       items=[ItemsEntry(group="g1", params=["p1", "p2"])])
    plan = plan_append(st, r2, seq=3, at=NOW)
    assert plan.new_items == [("g1", "p2")]
    assert plan.receipt.already_present == ["g1/p1"] and plan.receipt.groups_new == []


def test_param_value_conflict_and_unknown_param_are_refused() -> None:
    st = fresh()
    apply_plan(st, plan_append(st, AppendRequest(
        request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
        items=[ItemsEntry(group="g1", params=["p1"])]), seq=2, at=NOW))
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r2",
                                      params=[ParamSet(id="p1", values={"k": 9})]),
                    seq=3, at=NOW)
    assert e.value.status == 409 and "p1" in e.value.message
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r3",
                                      items=[ItemsEntry(group="g1", params=["nope"])]),
                    seq=3, at=NOW)
    assert e.value.status == 400 and "nope" in e.value.message


def test_sealed_workload_refuses_appends_and_seal_finishes_empty() -> None:
    st = fresh()
    apply(st, Event(seq=2, at=NOW, kind="sealed"))
    assert effective_phase(st) == "finished" and progress(st) == "finished"
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r1",
                                      params=[ParamSet(id="p", values={})]), seq=3, at=NOW)
    assert e.value.status == 409 and "sealed" in e.value.message


def test_receipt_key_lists_are_capped() -> None:
    st = fresh()
    items = [ItemsEntry(group=f"g{i}", params=["p"]) for i in range(RECEIPT_KEYS_MAX + 5)]
    plan = plan_append(st, AppendRequest(request_id="r", params=[ParamSet(id="p", values={})],
                                         items=items), seq=2, at=NOW)
    assert plan.receipt.items_added == RECEIPT_KEYS_MAX + 5
    assert len(plan.receipt.added) == RECEIPT_KEYS_MAX and plan.receipt.added_truncated
    # I-4: new groups are capped the same way (one group per item here)
    assert len(plan.receipt.groups_new) == RECEIPT_KEYS_MAX
    assert plan.receipt.groups_new_truncated
    small = plan_append(fresh(), AppendRequest(
        request_id="r", params=[ParamSet(id="p", values={})],
        items=[ItemsEntry(group="g", params=["p"])]), seq=2, at=NOW)
    assert small.receipt.groups_new == ["g"] and not small.receipt.groups_new_truncated


def test_apply_rejects_gaps_and_unknown_kinds() -> None:
    st = fresh()
    with pytest.raises(ValueError):
        apply(st, Event(seq=5, at=NOW, kind="sealed"))
    with pytest.raises(ValueError, match="newer lab"):
        apply(st, Event(seq=2, at=NOW, kind="teleported"))


def test_status_view_counts_and_progress() -> None:
    st = fresh()
    apply_plan(st, plan_append(st, AppendRequest(
        request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
        items=[ItemsEntry(group="g1", params=["p1"])]), seq=2, at=NOW))
    v = status_view(st)
    assert v["items"] == {"accepted": 1, "queued": 1, "running": 0, "succeeded": 0,
                          "failed": 0, "cancelled": 0}
    assert v["progress"] == "working" and v["intake"] == "open" and v["phase"] == "open"
    assert v["workers"] == {"limit": 2, "running": 0, "starting": 0} and v["last_event_seq"] == 2
    m = manifest_view(st)
    assert m["complete"] is False and m["items"][0]["params"] == {"k": 1}


def test_status_view_waiting_reason_and_blocked() -> None:
    """Task 4b (P2-R16): the reader's ``waiting_reason`` is the status's while items are queued;
    ``blocked: ...`` makes ``progress`` ``blocked``; the workload's own pause wins over both."""
    st = fresh()
    apply_plan(st, plan_append(st, AppendRequest(
        request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
        items=[ItemsEntry(group="g1", params=["p1"])]), seq=2, at=NOW))
    why = "blocked: can never start as specified: a LimitRange caps cpu at 500m"
    blocked = {"running": 0, "starting": 0, "waiting_reason": why}
    v = status_view(st, workers=blocked)  # type: ignore[arg-type]
    assert v["progress"] == "blocked" and v["waiting_reason"] == why
    assert v["workers"] == {"limit": 2, "running": 0, "starting": 0}  # the reason is top-level
    v = status_view(st, workers={"running": 0, "starting": 1,  # type: ignore[arg-type]
                                 "waiting_reason": "gpu_cap"})
    assert v["progress"] == "working" and v["waiting_reason"] == "gpu_cap"
    v = status_view(st)  # without a reader: nothing to say but the workload's own pause
    assert v["progress"] == "working" and v["waiting_reason"] is None
    apply(st, Event(seq=3, at=NOW, kind="paused"))
    for workers in (None, blocked):
        v = status_view(st, workers=workers)  # type: ignore[arg-type]
        assert v["waiting_reason"] == "paused" and v["progress"] == "working"
    # nothing queued: nothing waits, whatever the controller last said
    empty = fresh()
    v = status_view(empty, workers=blocked)  # type: ignore[arg-type]
    assert v["progress"] == "caught_up" and v["waiting_reason"] is None


def test_names_in_append_requests_are_validated() -> None:
    ok = ParamSet(id="p", values={})
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", items=[ItemsEntry(group="../x", params=["p"])])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", items=[ItemsEntry(group="a/b", params=["p"])])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", params=[ParamSet(id=".p", values={})])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", params=[ok], items=[ItemsEntry(group="g", params=["x/y"])])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r/1", params=[ok])


def test_apply_fails_loud_on_a_duplicate_item() -> None:
    st = fresh()
    req = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={})],
                        items=[ItemsEntry(group="g1", params=["p1"])])
    plan = plan_append(st, req, seq=2, at=NOW)
    apply_plan(st, plan)
    again = plan_append(fresh(), req, seq=3, at=NOW)
    with pytest.raises(ValueError, match="re-adds"):
        apply(st, Event(seq=3, at=NOW, kind="appended", data=appended_data(again)))
    assert st.last_seq == 2 and st.items["g1/p1"].added_seq == 2


def test_wire_models_refuse_unknown_fields() -> None:
    """I-5: a misspelled or newer field is refused, never silently dropped."""
    with pytest.raises(ValidationError, match="item"):
        AppendRequest.model_validate({"request_id": "r1", "params": [{"id": "p", "values": {}}],
                                      "item": [{"group": "g", "params": ["p"]}]})
    with pytest.raises(ValidationError, match="valuez"):
        ParamSet.model_validate({"id": "p", "values": {}, "valuez": {}})
    with pytest.raises(ValidationError, match="param"):
        ItemsEntry.model_validate({"group": "g", "params": ["p"], "param": ["q"]})
    data = spec().model_dump(mode="json") | {"priority": 9}
    with pytest.raises(ValidationError, match="priority"):
        WorkloadSpec.model_validate(data)
    # free-form values stay free-form
    assert ParamSet.model_validate({"id": "p", "values": {"anything": {"x": 1}}}).values


def test_state_carries_its_format() -> None:
    from lab.openshift.workload.model import FORMAT

    assert fresh().format == FORMAT
    assert WorkloadState.model_validate_json(fresh().model_dump_json()).format == FORMAT


def test_state_keeps_only_a_reference_per_request() -> None:
    """I-4: the state keeps (digest, seq) per request id, not the whole receipt -- at 1e5
    appends the receipts were most of a ~253 MiB state, and every snapshot carried them."""
    from lab.openshift.workload.model import RequestRef

    st = fresh()
    req = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={})],
                        items=[ItemsEntry(group="g1", params=["p1"])])
    apply_plan(st, plan_append(st, req, seq=2, at=NOW))
    assert st.requests == {"r1": RequestRef(digest=req.digest(), seq=2)}
    again = WorkloadState.model_validate_json(st.model_dump_json())
    assert again.requests == st.requests
    dumped = st.model_dump_json()
    assert '"already_present"' not in dumped and '"accepted_at"' not in dumped


def test_status_view_timestamps_are_iso_8601() -> None:
    import json

    st = fresh()
    assert status_view(st)["sealed_at"] is None
    apply(st, Event(seq=2, at=NOW, kind="sealed"))
    v = status_view(st)
    assert v["created_at"] == v["sealed_at"] == "2026-12-07T12:00:00Z"
    json.dumps(v)
    json.dumps(manifest_view(st))
