"""lab.fleet.live: the pure core of a live run (messages, the referee, versions, timings)."""

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from lab.fleet.live import (
    GOAL_PREFIX,
    LIVE_IN_NAME,
    LIVE_LINE_MAX_BYTES,
    LIVE_MAX_MESSAGES,
    LIVE_OUT_NAME,
    REFEREE_TIMEOUT_S,
    LiveRun,
    LiveStateError,
    Message,
    R2Clock,
    RefereeFault,
    call_referee,
    parse_live_lines,
    parse_outbox,
    run_params,
)
from lab.fleet.model import FleetTask, LiveRuntime

T0 = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
T1, T2, T3, T4, T5 = (T0 + timedelta(seconds=10 * i) for i in range(1, 6))


def counting(state, messages, params):
    """public = {"n": messages so far with payload {"bump": true}}; done when n reaches 3."""
    n = 0 if state is None else state["n"]
    verdicts = []
    for m in messages:
        bump = m["payload"].get("bump") is True
        n += bump
        verdicts.append({"ok": bump})
    return {"state": {"n": n}, "public": {"n": n}, "verdicts": verdicts, "done": n >= 3,
            "reason": f"n reached {n}" if n >= 3 else "", "summary": {"n": n}}


class Spy:
    """``counting``, recording every call's messages."""

    def __init__(self):
        self.calls = []

    def __call__(self, state, messages, params):
        self.calls.append(messages)
        return counting(state, messages, params)

    def seqs(self):
        return [[m["seq"] for m in c] for c in self.calls]


def msg(seq=1, payload=None, *, task_id="t1", attempt=1, machine="m1", received_at=T1,
        read_at=None):
    return Message(task_id=task_id, attempt=attempt, machine=machine, seq=seq, read_at=read_at,
                   received_at=received_at,
                   payload={"bump": True} if payload is None else payload)


def log_lines(tmp_path):
    return (tmp_path / "live" / "log.jsonl").read_text().splitlines()


def call_lines(tmp_path):
    return [json.loads(ln) for ln in log_lines(tmp_path) if json.loads(ln)["kind"] == "call"]


def test_constants_are_the_wire_contract():
    assert (LIVE_LINE_MAX_BYTES, LIVE_MAX_MESSAGES, REFEREE_TIMEOUT_S) == (4096, 1000, 10.0)
    assert (LIVE_IN_NAME, LIVE_OUT_NAME, GOAL_PREFIX) == (
        "live_in.json", "live_out.jsonl", "goal reached")


def test_message_ident_and_referee_view():
    m = msg(seq=4, payload={"x": 1}, task_id="a", attempt=2, machine="vast:7")
    assert m.ident == ("a", 2, 4)
    assert m.to_referee() == {"task_id": "a", "attempt": 2, "machine": "vast:7", "seq": 4,
                              "received_at": T1.isoformat(timespec="milliseconds"),
                              "payload": {"x": 1}}


def test_open_starts_at_version_zero_and_persists(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {"difficulty": "52"}, T0)
    assert (run.version, run.public, run.done, run.reason, run.summary) == (
        0, {"n": 0}, False, "", {"n": 0})
    assert spy.calls == [[]]  # the initial call: (None, [], params)
    state = json.loads((tmp_path / "live" / "state.json").read_text())
    assert state["version"] == 0 and state["referee_state"] == {"n": 0}
    assert state["params"] == {"difficulty": "52"}
    [line] = call_lines(tmp_path)
    assert line["ids"] == [] and line["version"] == 0
    doc = run.state_doc(T1)
    assert doc == {"version": 0, "public": {"n": 0},
                   "published_at": T1.isoformat(timespec="milliseconds")}

    def never(*a):
        raise AssertionError("a restart must not call the referee")

    again = LiveRun.open(tmp_path, never, {"difficulty": "52"}, T2)
    assert (again.version, again.public, again.summary) == (0, {"n": 0}, {"n": 0})
    # version 0's publish time survived the restart: the restart's republish carries it
    assert again.state_doc(T3)["published_at"] == T1.isoformat(timespec="milliseconds")


def test_open_raises_on_a_bad_initial_call(tmp_path):
    with pytest.raises(RefereeFault):
        LiveRun.open(tmp_path, lambda s, m, p: None, {}, T0)
    assert not (tmp_path / "live" / "state.json").exists()


def test_deliver_bumps_version_only_when_public_changes(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    res = run.deliver([msg(seq=1, payload={"bump": False})], T1)
    assert res.published is None and run.version == 0 and not res.done
    res = run.deliver([msg(seq=2, payload={"bump": True})], T2)
    assert res.published["version"] == 1 and run.version == 1
    assert res.published == {"version": 1, "public": {"n": 1},
                             "published_at": T2.isoformat(timespec="milliseconds")}
    lines = call_lines(tmp_path)
    assert [ln["version"] for ln in lines] == [0, 0, 1]
    assert lines[2]["ids"] == [["t1", 1, 2]] and lines[2]["verdicts"] == [{"ok": True}]
    assert lines[2]["machines"] == ["m1"]
    assert json.loads((tmp_path / "live" / "state.json").read_text())["version"] == 1


def test_deliver_with_nothing_new_calls_no_referee(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    before = log_lines(tmp_path)
    res = run.deliver([], T1)
    assert res.published is None and not res.done and len(spy.calls) == 1
    assert log_lines(tmp_path) == before


def test_deliver_is_exactly_once_across_restart(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1)], T1)
    spy = Spy()
    again = LiveRun.open(tmp_path, spy, {}, T2)
    assert again.deliver([msg(seq=1), msg(seq=2)], T3).published["version"] == 2
    assert spy.seqs() == [[2]]  # the referee sees only seq 2
    assert again.public == {"n": 2}
    assert again.deliver([msg(seq=1), msg(seq=2)], T4).published is None
    assert spy.seqs() == [[2]]
    assert again.runtime().messages == 2


def test_deliver_takes_one_copy_of_a_message_read_twice_in_a_pass(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    from_archive = msg(seq=1, received_at=T2)
    from_outbox = msg(seq=1, received_at=T1, read_at=T0)
    run.deliver([from_archive, from_outbox], T3)
    assert spy.seqs()[1:] == [[1]]
    assert call_lines(tmp_path)[-1]["read_at"] == [T0.isoformat(timespec="milliseconds")]


def test_deliver_orders_by_arrival_then_identity(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    batch = [msg(seq=2, task_id="b", received_at=T2), msg(seq=1, task_id="b", received_at=T2),
             msg(seq=9, task_id="a", attempt=2, received_at=T2),
             msg(seq=9, task_id="a", attempt=1, received_at=T2),
             msg(seq=5, task_id="z", received_at=T1)]
    run.deliver(batch, T3)
    got = [(m["task_id"], m["attempt"], m["seq"]) for m in spy.calls[1]]
    assert got == [("z", 1, 5), ("a", 1, 9), ("a", 2, 9), ("b", 1, 1), ("b", 1, 2)]


def test_done_stops_delivery(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    run.deliver([msg(seq=1), msg(seq=2)], T1)
    res = run.deliver([msg(seq=3)], T2)
    assert res.done and res.reason == "n reached 3" and run.done
    assert res.published["version"] == 2
    n_calls, n_lines = len(spy.calls), len(log_lines(tmp_path))
    res = run.deliver([msg(seq=5)], T3)
    assert res.done and res.published is None and res.reason == "n reached 3"
    assert len(spy.calls) == n_calls and len(log_lines(tmp_path)) == n_lines
    again = LiveRun.open(tmp_path, spy, {}, T4)
    assert again.done and again.reason == "n reached 3"
    assert again.deliver([msg(seq=6)], T5).published is None and len(spy.calls) == n_calls
    rt = again.runtime()
    assert rt.done and rt.reason == "n reached 3" and rt.messages == 3


# --- a re-run of an attempt numbers its lines from 1 again (endphase finding, 2026-12-22) ---
# A worker that restarts before its result is delivered runs the same (task, attempt) from
# scratch, so its messages reuse seqs an earlier run already sent. Same ident + same payload is a
# re-read (outbox again, archive copy, loop restart); same ident + another payload is a new
# message and must reach the referee once.


def _state(tmp_path):
    return json.loads((tmp_path / "live" / "state.json").read_text())


def test_a_rerun_message_with_a_reused_seq_is_delivered_once(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    first = msg(seq=1, payload={"bump": False, "hit": 13})
    run.deliver([first], T1)
    rerun = msg(seq=1, payload={"bump": True, "hit": 860}, received_at=T2)
    res = run.deliver([first, rerun], T2)
    assert [[m["payload"] for m in c] for c in spy.calls[2:]] == [[{"bump": True, "hit": 860}]]
    assert res.published["version"] == 1 and run.public == {"n": 1}
    # the next read of the re-run's outbox (and its archive copy) gives nothing new
    assert run.deliver([rerun, msg(seq=1, payload={"hit": 860, "bump": True})], T3).published \
        is None
    assert len(spy.calls) == 3
    assert run.runtime().messages == 2
    assert run.rerun_messages == 1 and _state(tmp_path)["rerun_messages"] == 1
    assert call_lines(tmp_path)[-1]["ids"] == [["t1", 1, 1]]


def test_an_identical_reread_is_never_redelivered(tmp_path):
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    run.deliver([msg(seq=1, payload={"bump": True, "a": [1, 2], "b": "x"})], T1)
    # key order is not part of a payload's identity
    again = msg(seq=1, payload={"b": "x", "a": [1, 2], "bump": True}, received_at=T2, read_at=T1)
    assert run.deliver([again], T3).published is None
    assert len(spy.calls) == 2 and run.rerun_messages == 0
    assert run.runtime().messages == 1


def test_rerun_dedup_survives_a_restart(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    old, new = msg(seq=1, payload={"bump": True, "v": 1}), msg(seq=1, payload={"bump": True,
                                                                             "v": 2})
    run.deliver([old], T1)
    run.deliver([new], T2)
    spy = Spy()
    again = LiveRun.open(tmp_path, spy, {}, T3)
    assert again.rerun_messages == 1 and again.runtime().messages == 2
    assert again.deliver([old, new], T4).published is None and spy.calls == []
    third = msg(seq=1, payload={"bump": True, "v": 3})  # a second restart of the attempt
    assert again.deliver([old, new, third], T5).published["version"] == 3
    assert [[m["payload"]["v"] for m in c] for c in spy.calls] == [[3]]
    assert again.rerun_messages == 2 and _state(tmp_path)["rerun_messages"] == 2
    # and again after a crash that lost the last log line (restored from state.json's tail)
    log = tmp_path / "live" / "log.jsonl"
    full = log.read_text()
    log.write_text(full[: full.rindex("\n", 0, len(full) - 1) + 1])
    spy2 = Spy()
    third_open = LiveRun.open(tmp_path, spy2, {}, T5)
    assert third_open.recovery and log.read_text() == full
    assert third_open.deliver([old, new, third], T5).published is None and spy2.calls == []
    assert third_open.rerun_messages == 2 and third_open.runtime().messages == 3


def test_two_runs_of_an_attempt_in_one_batch_each_go_once(tmp_path):
    """The old run's archive and the re-run's outbox read in the same pass: both new."""
    spy = Spy()
    run = LiveRun.open(tmp_path, spy, {}, T0)
    a = msg(seq=1, payload={"bump": True, "v": 1}, received_at=T2)
    a_outbox = msg(seq=1, payload={"bump": True, "v": 1}, received_at=T1, read_at=T0)
    b = msg(seq=1, payload={"bump": True, "v": 2}, received_at=T2)
    run.deliver([a, b, a_outbox], T3)
    [batch] = spy.calls[1:]
    assert sorted(m["payload"]["v"] for m in batch) == [1, 2]
    assert call_lines(tmp_path)[-1]["read_at"].count(T0.isoformat(timespec="milliseconds")) == 1
    assert run.rerun_messages == 1 and run.runtime().messages == 2


def _strip_to_old_format(tmp_path):
    """The live files as the lab wrote them before payload digests existed."""
    live = tmp_path / "live"
    lines = [json.loads(ln) for ln in (live / "log.jsonl").read_text().splitlines()]
    for ln in lines:
        ln.pop("payload_sha256", None)
    (live / "log.jsonl").write_text("".join(
        json.dumps(ln, separators=(",", ":")) + "\n" for ln in lines))
    state = _state(tmp_path)
    state.pop("rerun_messages", None)
    tail = [json.loads(t) for t in state["tail"]]
    for t in tail:
        t.pop("payload_sha256", None)
    state["tail"] = [json.dumps(t, separators=(",", ":")) for t in tail]
    (live / "state.json").write_text(json.dumps(state, separators=(",", ":")))


def test_an_old_format_state_loads_and_keeps_what_it_delivered(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1, payload={"bump": True, "v": 1})], T1)
    _strip_to_old_format(tmp_path)
    assert "payload_sha256" not in log_lines(tmp_path)[-1]
    spy = Spy()
    old = LiveRun.open(tmp_path, spy, {}, T2)
    assert old.recovery is None and old.version == 1 and old.runtime().messages == 1
    assert old.rerun_messages == 0
    # what it delivered before stays delivered, whatever the payload (no digest to compare)
    assert old.deliver([msg(seq=1, payload={"bump": True, "v": 1})], T3).published is None
    assert old.deliver([msg(seq=1, payload={"bump": True, "v": 9})], T3).published is None
    assert spy.calls == []
    # what it delivers from now on is told apart by payload
    old.deliver([msg(seq=2, payload={"bump": True, "v": 2})], T4)
    old.deliver([msg(seq=2, payload={"bump": True, "v": 2}),
                 msg(seq=2, payload={"bump": True, "v": 3})], T5)
    assert [[(m["seq"], m["payload"]["v"]) for m in c] for c in spy.calls] == [
        [(2, 2)], [(2, 3)]]
    assert old.rerun_messages == 1
    again = LiveRun.open(tmp_path, Spy(), {}, T5)
    assert again.rerun_messages == 1 and again.runtime().messages == 3


def test_a_call_line_with_a_malformed_digest_list_is_refused(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1), msg(seq=2)], T1)
    live = tmp_path / "live"
    lines = log_lines(tmp_path)
    last = json.loads(lines[-1])
    last["payload_sha256"] = last["payload_sha256"][:1]  # shorter than ids
    (live / "log.jsonl").write_text("\n".join([*lines[:-1], json.dumps(last)]) + "\n")
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T2)


def raiser(state, messages, params):
    raise ValueError("boom")


def returns_none(state, messages, params):
    return None


def missing_key(state, messages, params):
    out = counting(state, messages, params)
    del out["summary"]
    return out


def extra_key(state, messages, params):
    return {**counting(state, messages, params), "extra": 1}


def short_verdicts(state, messages, params):
    return {**counting(state, messages, params), "verdicts": []}


def int_done(state, messages, params):
    return {**counting(state, messages, params), "done": 0}


def list_state(state, messages, params):
    return {**counting(state, messages, params), "state": []}


def str_verdicts(state, messages, params):
    out = counting(state, messages, params)
    return {**out, "verdicts": ["ok" for _ in out["verdicts"]]}


def unserialisable(state, messages, params):
    return {**counting(state, messages, params), "summary": {"x": {1, 2}}}


def nan_summary(state, messages, params):
    return {**counting(state, messages, params), "summary": {"x": float("nan")}}


def exits(state, messages, params):
    raise SystemExit(3)


def test_referee_faults():
    one = [msg().to_referee()]
    for fn in (raiser, returns_none, missing_key, extra_key, short_verdicts, int_done,
               list_state, str_verdicts, unserialisable, nan_summary, exits):
        with pytest.raises(RefereeFault):
            call_referee(fn, None, one, {})
    with pytest.raises(RefereeFault, match="raised ValueError: boom"):
        call_referee(raiser, None, [], {})
    with pytest.raises(RefereeFault, match="NoneType"):
        call_referee(returns_none, None, [], {})
    with pytest.raises(RefereeFault, match="summary"):
        call_referee(missing_key, None, [], {})
    with pytest.raises(RefereeFault, match="0 verdicts for 1 message"):
        call_referee(short_verdicts, None, one, {})

    def sleeper(state, messages, params):
        time.sleep(0.5)
        return counting(state, messages, params)

    t = time.monotonic()
    with pytest.raises(RefereeFault, match="longer than 0.1 s"):
        call_referee(sleeper, None, [], {}, timeout_s=0.1)
    assert time.monotonic() - t < 0.4
    reply = call_referee(counting, {"n": 1}, one, {"k": "v"})
    assert (reply.state, reply.public, reply.verdicts, reply.done, reply.reason, reply.summary) == (
        {"n": 2}, {"n": 2}, [{"ok": True}], False, "", {"n": 2})


def test_a_referee_fault_leaves_the_run_unchanged(tmp_path):
    calls = []

    def mutate_then_raise(state, messages, params):
        if state is not None:
            calls.append(1)
            state["n"] = 99  # a copy: must not reach the run's state
            raise RuntimeError("late")
        return counting(state, messages, params)

    run = LiveRun.open(tmp_path, mutate_then_raise, {}, T0)
    state_before = (tmp_path / "live" / "state.json").read_text()
    log_before = log_lines(tmp_path)
    with pytest.raises(RefereeFault, match="RuntimeError: late"):
        run.deliver([msg(seq=1)], T1)
    assert calls == [1]
    assert (tmp_path / "live" / "state.json").read_text() == state_before
    assert log_lines(tmp_path) == log_before
    assert run.version == 0 and run.public == {"n": 0} and run.runtime().messages == 0
    # nothing was delivered: a good referee gets the message next time
    run._fn = counting
    assert run.deliver([msg(seq=1)], T2).published["version"] == 1
    assert run.public == {"n": 1}  # counted from 0: the referee's 99 never reached the run


def outbox(messages, *, task_id="t1", attempt=1, seen=(), dropped=0, offset=0.25):
    return {"task_id": task_id, "attempt": attempt, "machine": "m1", "clock_offset_s": offset,
            "messages": messages, "seen": list(seen), "dropped": dropped, "final": False}


def big_outbox(n):
    return outbox([{"seq": i, "read_at": T0.isoformat(), "payload": {"i": i}}
                   for i in range(1, n + 1)])


def parse(raw, **kw):
    args = {"task_id": "t1", "attempt": 1, "machine": "m1", "received_at": T1, **kw}
    return parse_outbox(raw, **args)


def test_parse_outbox_reads_the_wire_format():
    doc = outbox([{"seq": 2, "read_at": T0.isoformat(), "payload": {"b": 2}},
                  {"seq": 1, "read_at": "2026-12-21T11:59:59Z", "payload": {"a": 1}}],
                 seen=[{"version": 0, "at": T0.isoformat()}, {"version": 1, "at": T1.isoformat()}],
                 dropped=2, offset=-1.5)
    out = parse(json.dumps(doc).encode(), machine="vast:9")
    assert [(m.seq, m.payload, m.machine, m.received_at) for m in out.messages] == [
        (1, {"a": 1}, "vast:9", T1), (2, {"b": 2}, "vast:9", T1)]
    assert out.messages[0].read_at == T0 - timedelta(seconds=1)
    assert out.messages[1].read_at == T0
    assert out.seen == [(0, T0), (1, T1)]
    assert out.dropped == 2 and out.clock_offset_s == -1.5


def test_parse_outbox_hostile_inputs():
    for raw in (b"not json", b"[]", b'{"messages": 5}', b"\xff\xfe", b"[" * 100_000,
                b'{"task_id": "t1", "attempt": 1, "messages": {"seq": 1}}',
                json.dumps(big_outbox(10_000)).encode()):
        out = parse(raw)
        assert len(out.messages) <= LIVE_MAX_MESSAGES
    out = parse(json.dumps(big_outbox(10_000)).encode())
    assert len(out.messages) == LIVE_MAX_MESSAGES and out.dropped == 9_000
    assert parse(b"not json").messages == [] and parse(b"not json").cause
    # a payload over 4 KB, a list payload, seq 0, a repeated seq, a bool seq, a string payload,
    # a NaN payload and a payload-less entry are dropped and counted; a bad read_at is not
    big = {"s": "x" * LIVE_LINE_MAX_BYTES}
    doc = outbox([{"seq": 1, "payload": {"ok": 1}, "read_at": "yesterday"},
                  {"seq": 2, "payload": big}, {"seq": 3, "payload": [1]}, {"seq": 0, "payload": {}},
                  {"seq": 1, "payload": {"again": 1}}, {"seq": True, "payload": {}},
                  {"seq": 4, "payload": "s"}, {"seq": 5, "payload": {"x": float("nan")}},
                  {"seq": 6}, "junk", {"seq": 1001, "payload": {}}], dropped=3)
    out = parse(json.dumps(doc).encode())
    assert [(m.seq, m.payload, m.read_at) for m in out.messages] == [(1, {"ok": 1}, None)]
    assert out.dropped == 3 + 10
    # the payload limit is on its compact JSON: exactly 4096 bytes passes
    fits = {"s": "x" * (LIVE_LINE_MAX_BYTES - len('{"s":""}'))}
    assert len(json.dumps(fits, separators=(",", ":"))) == LIVE_LINE_MAX_BYTES
    out = parse(json.dumps(outbox([{"seq": 1, "payload": fits}])).encode())
    assert len(out.messages) == 1 and out.dropped == 0
    # hostile counts, offsets and seen entries are not trusted either
    doc = outbox([], dropped=-5, offset=float("inf"),
                 seen=[{"version": -1, "at": T0.isoformat()}, {"version": 1, "at": "noon"},
                       {"version": True, "at": T0.isoformat()}, 7, {"version": 2, "at": 5}])
    out = parse(json.dumps(doc).encode())
    assert out.dropped == 0 and out.clock_offset_s is None and out.seen == []
    # numbers and times that overflow when converted
    doc = outbox([{"seq": 1, "payload": {}, "read_at": "0001-01-01T00:00:00+23:59"}],
                 offset=10**400, seen=[{"version": 1, "at": "9999-12-31T23:59:59-23:59"}])
    out = parse(json.dumps(doc).encode())
    assert out.clock_offset_s is None and out.seen == [] and out.messages[0].read_at is None


def test_parse_outbox_of_another_attempt_is_empty():
    doc = big_outbox(3)
    for kw in ({"task_id": "t2"}, {"attempt": 2}):
        out = parse(json.dumps(doc).encode(), **kw)
        assert out.messages == [] and out.seen == [] and out.dropped == 3 and out.cause
    doc["attempt"] = True  # a bool is not the attempt 1
    out = parse(json.dumps(doc).encode())
    assert out.messages == [] and out.dropped == 3


def test_parse_live_lines_numbering_matches_the_outbox():
    lines = [{"a": 1}, {"b": 2}, {"c": 3}]
    data = b"".join(json.dumps(x).encode() + b"\n" for x in lines) + b'{"partial": '
    got, dropped = parse_live_lines(data, task_id="t1", attempt=1, machine="m1", received_at=T2)
    assert dropped == 0
    assert [(m.seq, m.payload, m.read_at, m.received_at) for m in got] == [
        (1, {"a": 1}, None, T2), (2, {"b": 2}, None, T2), (3, {"c": 3}, None, T2)]
    doc = outbox([{"seq": i, "read_at": T0.isoformat(), "payload": x}
                  for i, x in enumerate(lines, start=1)])
    from_outbox = parse(json.dumps(doc).encode())
    assert [(m.ident, m.payload) for m in got] == [(m.ident, m.payload)
                                                    for m in from_outbox.messages]


def test_parse_live_lines_limits():
    long_line = json.dumps({"s": "x" * LIVE_LINE_MAX_BYTES}).encode()
    padded = b'{"a": ' + b" " * LIVE_LINE_MAX_BYTES + b"1}"  # the line is over, not its payload
    data = b"\n".join([b'{"a": 1}', long_line, padded, b"[1, 2]", b"", b"not json", b"\xff",
                       b'{"x": NaN}', b'{"b": 2}']) + b"\n"
    got, dropped = parse_live_lines(data, task_id="t1", attempt=1, machine="m1", received_at=T2)
    assert [(m.seq, m.payload) for m in got] == [(1, {"a": 1}), (9, {"b": 2})]
    assert dropped == 7
    many = b"".join(b'{"i": %d}\n' % i for i in range(1, 1_201))
    got, dropped = parse_live_lines(many, task_id="t1", attempt=1, machine="m1", received_at=T2)
    assert len(got) == LIVE_MAX_MESSAGES and got[-1].seq == LIVE_MAX_MESSAGES
    assert dropped == 200
    # exactly LIVE_LINE_MAX_BYTES bytes (its newline not counted) passes
    edge = json.dumps({"s": "x" * (LIVE_LINE_MAX_BYTES - len('{"s": ""}'))}).encode()
    assert len(edge) == LIVE_LINE_MAX_BYTES
    got, dropped = parse_live_lines(edge + b"\n", task_id="t1", attempt=1, machine="m1",
                                    received_at=T2)
    assert len(got) == 1 and dropped == 0


def test_run_params_keeps_single_valued_keys():
    tasks = [FleetTask(task_id="a", overrides=["difficulty=52", "seed_x=1"], seed=0, cycles=1),
             FleetTask(task_id="b", overrides=["difficulty=52", "seed_x=2"], seed=1, cycles=1)]
    assert run_params(tasks) == {"difficulty": "52"}
    tasks.append(FleetTask(task_id="c", overrides=["seed_x=3", "url=a=b"], seed=2, cycles=1))
    assert run_params(tasks) == {}  # difficulty is missing from c
    one = [FleetTask(task_id="a", overrides=["url=a=b", "k=1", "flag"], seed=0, cycles=1)]
    assert run_params(one) == {"url": "a=b", "k": "1"}
    assert run_params([]) == {}


def test_r2_clock_median_offset():
    c = R2Clock()
    assert c.offset_s is None and c.to_r2(T0) == T0
    c.observe(None, T0)
    assert c.offset_s is None
    for s in (2.0, 3.0, 100.0):  # an outlier does not move the median
        c.observe(T0 + timedelta(seconds=s), T0)
    assert c.offset_s == 3.0 and c.to_r2(T1) == T1 + timedelta(seconds=3)
    for _ in range(15):  # only the last 15 samples count
        c.observe(T0 - timedelta(seconds=1), T0)
    assert c.offset_s == -1.0


def test_runtime_latencies(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    rt = run.runtime()
    assert isinstance(rt, LiveRuntime) and rt.version == 0 and rt.down_s.n == 0
    assert rt.up_s.median_s is None and rt.reason is None
    run.state_doc(T0)
    res = run.deliver([msg(seq=1, read_at=T0 - timedelta(seconds=4)),
                       msg(seq=2, read_at=T0 - timedelta(seconds=2)), msg(seq=3)], T0)
    assert res.published["published_at"] == T0.isoformat(timespec="milliseconds")
    run.note_seen("m1", [(0, T0 + timedelta(seconds=1)), (1, T0 + timedelta(seconds=5))])
    run.note_seen("m1", [(1, T0 + timedelta(seconds=50))])  # not a first sighting
    run.note_seen("m2", [(1, T0 + timedelta(seconds=7)), (9, T0)])  # version 9 never existed
    run.note_pass(0.5)
    run.note_pass(1.5)
    run.note_pass(0.25)
    rt = run.runtime()
    assert (rt.up_s.n, rt.up_s.median_s, rt.up_s.max_s) == (2, 3.0, 4.0)
    assert (rt.down_s.n, rt.down_s.median_s, rt.down_s.max_s) == (3, 5.0, 7.0)
    assert (rt.pass_s.n, rt.pass_s.median_s, rt.pass_s.max_s) == (3, 0.5, 1.5)
    assert rt.messages == 3 and rt.version == 1 and rt.summary == {"n": 3}
    # the timings survive a restart (pass times are this process's own)
    again = LiveRun.open(tmp_path, counting, {}, T1)
    again.note_seen("m1", [(1, T0 + timedelta(seconds=60))])
    rt2 = again.runtime()
    assert rt2.up_s == rt.up_s and rt2.down_s == rt.down_s and rt2.pass_s.n == 0
    seen = [json.loads(ln) for ln in log_lines(tmp_path) if json.loads(ln)["kind"] == "seen"]
    assert [s["machine"] for s in seen] == ["m1", "m2"]
    assert seen[0]["seen"] == [[0, (T0 + timedelta(seconds=1)).isoformat(timespec="milliseconds"),
                                1.0],
                               [1, (T0 + timedelta(seconds=5)).isoformat(timespec="milliseconds"),
                                5.0]]


def test_dropped_counts_keep_each_attempts_largest(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.note_dropped("t1", 1, 2)
    run.note_dropped("t1", 1, 1)  # a re-read of the same attempt: not added
    run.note_dropped("t1", 2, 3)
    run.note_dropped("t2", 1, 0)
    assert run.runtime().dropped == 5
    run.deliver([msg(seq=1)], T1)  # persisted with the state
    assert LiveRun.open(tmp_path, counting, {}, T2).runtime().dropped == 5


def test_state_doc_keeps_the_first_publish_time(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    assert run.state_doc(T1)["published_at"] == T1.isoformat(timespec="milliseconds")
    assert run.state_doc(T2)["published_at"] == T1.isoformat(timespec="milliseconds")
    doc = run.state_doc(T2)
    doc["public"]["n"] = 42  # the caller's copy
    assert run.public == {"n": 0}


def test_log_lines_since_and_referee_json(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    assert len(run.log_lines_since(0)) == 1
    run.deliver([msg(seq=1)], T1)
    run.note_seen("m1", [(1, T2)])
    assert [json.loads(ln)["kind"] for ln in run.log_lines_since(1)] == ["call", "seen"]
    assert run.log_lines_since(3) == []
    assert run.log_lines_since(0) == log_lines(tmp_path)
    again = LiveRun.open(tmp_path, counting, {}, T3)
    assert again.log_lines_since(0) == log_lines(tmp_path)
    ref = json.loads(again.referee_json())
    assert ref["version"] == 1 and ref["referee_state"] == {"n": 1}
    assert ref == json.loads((tmp_path / "live" / "state.json").read_text())


def test_restart_restores_a_log_line_lost_in_a_crash(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1)], T1)
    run.deliver([msg(seq=2)], T2)
    log = tmp_path / "live" / "log.jsonl"
    full = log.read_text()
    # the crash came after state.json was written and mid-way through the log append
    log.write_text(full[: full.rindex("\n", 0, len(full) - 1) + 1] + '{"kind": "ca')
    spy = Spy()
    again = LiveRun.open(tmp_path, spy, {}, T3)
    assert again.recovery and log.read_text() == full
    again.deliver([msg(seq=1), msg(seq=2), msg(seq=3)], T4)
    assert spy.seqs() == [[3]] and again.public == {"n": 3}


def test_open_refuses_files_it_did_not_write(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1)], T1)
    run.deliver([msg(seq=2)], T2)
    live = tmp_path / "live"
    state, log = (live / "state.json").read_text(), (live / "log.jsonl").read_text()
    (live / "log.jsonl").write_text(log.splitlines(keepends=True)[0])  # two calls lost
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T3)
    (live / "log.jsonl").write_text(log)
    (live / "state.json").write_text("{torn")
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T3)
    (live / "state.json").unlink()  # a log with no state: never start over at version 0
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T3)
    (live / "state.json").write_text(state)
    (live / "log.jsonl").write_text(log + "not json\n")
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T3)


def test_live_state_error_is_not_a_value_error():
    """The loop refuses a run on any exception from ``open``; ``LiveStateError`` is its own kind
    so that a caller catching ``ValueError`` for something else never swallows it."""
    assert issubclass(LiveStateError, Exception)
    assert not issubclass(LiveStateError, ValueError)


def test_reopen_with_other_params_is_refused(tmp_path):
    """The saved state belongs to the referee params it was made with: files left by a run of
    other params are refused, never carried on under these."""
    LiveRun.open(tmp_path, counting, {"difficulty": "52"}, T0)
    with pytest.raises(LiveStateError, match="params"):
        LiveRun.open(tmp_path, counting, {"difficulty": "53"}, T1)
    assert LiveRun.open(tmp_path, counting, {"difficulty": "52"}, T1).version == 0


def test_reopen_with_another_referee_file_is_refused(tmp_path):
    """M-1: the state records the referee file's hash; a reopen whose file differs is refused,
    naming the file. A state without a hash (an older run) is accepted and records none."""
    LiveRun.open(tmp_path, counting, {}, T0, referee_sha256="a" * 64, referee_name="ref.py")
    with pytest.raises(LiveStateError, match="ref.py"):
        LiveRun.open(tmp_path, counting, {}, T1, referee_sha256="b" * 64, referee_name="ref.py")
    LiveRun.open(tmp_path, counting, {}, T1, referee_sha256="a" * 64, referee_name="ref.py")
    state = tmp_path / "live" / "state.json"
    doc = json.loads(state.read_text())
    assert doc["referee_sha256"] == "a" * 64
    del doc["referee_sha256"]
    state.write_text(json.dumps(doc))
    run = LiveRun.open(tmp_path, counting, {}, T1, referee_sha256="b" * 64, referee_name="ref.py")
    assert run.version == 0
    assert "referee_sha256" not in json.loads(run.referee_json())


@pytest.mark.parametrize("how", ["nested too deep", "huge version key", "overflowing seen"])
def test_open_turns_pathological_files_into_live_state_error(tmp_path, how):
    """Files that make the parsers raise something other than ``ValueError`` -- nesting past
    the recursion limit, an int too long to convert, a number too big for a float -- are
    refused as files this lab did not write, like any other."""
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.note_seen("m1", [(0, T1)])
    state, log = tmp_path / "live" / "state.json", tmp_path / "live" / "log.jsonl"
    if how == "nested too deep":
        state.write_text("[" * 100_000 + "]" * 100_000)
    elif how == "huge version key":
        doc = json.loads(state.read_text())
        doc["published_at"]["9" * 5000] = "2026-12-21T12:00:00.000+00:00"
        state.write_text(json.dumps(doc))
    else:
        line = {"kind": "seen", "machine": "m2", "seen": [[0, "2026-12-21T12:00:10.000+00:00",
                                                          10**400]]}
        log.write_text(log.read_text() + json.dumps(line) + "\n")
    with pytest.raises(LiveStateError):
        LiveRun.open(tmp_path, counting, {}, T1)


def test_call_lines_carry_the_delivered_payloads_aligned_with_ids(tmp_path):
    """Every delivered message's payload is in its call line (``payloads``, aligned with ``ids``),
    so a payload the referee ignores (a powchain ``stat`` line) is still in the log."""
    run = LiveRun.open(tmp_path, counting, {}, T0)
    a = msg(seq=1, payload={"bump": True, "v": 1})
    b = msg(seq=2, payload={"type": "stat", "epoch": 7, "tries": 123})
    run.deliver([a, b], T1)
    line = call_lines(tmp_path)[-1]
    assert [i[2] for i in line["ids"]] == [1, 2]
    assert line["payloads"] == [a.payload, b.payload]
    assert len(line["payloads"]) == len(line["payload_sha256"]) == len(line["ids"])


def test_a_log_without_payloads_still_reopens_and_new_lines_add_them(tmp_path):
    """A call line from before ``payloads`` existed folds as it did; the next call carries them."""
    run = LiveRun.open(tmp_path, counting, {}, T0)
    run.deliver([msg(seq=1)], T1)
    live = tmp_path / "live"
    lines = [json.loads(ln) for ln in (live / "log.jsonl").read_text().splitlines()]
    for ln in lines:
        ln.pop("payloads", None)
    (live / "log.jsonl").write_text("".join(
        json.dumps(ln, separators=(",", ":")) + "\n" for ln in lines))
    state = _state(tmp_path)
    state["tail"] = [json.dumps({k: v for k, v in json.loads(t).items() if k != "payloads"},
                                separators=(",", ":")) for t in state["tail"]]
    (live / "state.json").write_text(json.dumps(state, separators=(",", ":")))
    assert "payloads" not in log_lines(tmp_path)[-1]
    again = LiveRun.open(tmp_path, counting, {}, T2)
    assert again.recovery is None and again.runtime().messages == 1
    again.deliver([msg(seq=2, payload={"bump": True, "v": 9})], T3)
    assert call_lines(tmp_path)[-1]["payloads"] == [{"bump": True, "v": 9}]
    assert LiveRun.open(tmp_path, counting, {}, T4).runtime().messages == 2


def test_powchain_message_budget_matches_the_lab_cap() -> None:
    """powchain's stat-line budget (EpochStats) is sized against the lab's per-attempt cap; a
    drift would let stat lines crowd hit lines past the cut. Read by AST: powchain is not a
    package of the lab."""
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "experiments/powchain/powchain.py"
    values = {
        node.targets[0].id: node.value.value
        for node in ast.parse(src.read_text()).body
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
    }
    assert values["LIVE_MAX_MESSAGES"] == LIVE_MAX_MESSAGES
