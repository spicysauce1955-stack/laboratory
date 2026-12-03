"""Stress tests of the OpenShift controller, run with ``-m stress`` (excluded by default): the long
seeded soak on the simulated cluster (``tests/fakes/ocp_sim.py``). A failure prints its seed, its
first 10 violations and the one command that replays it.

Size: **20 seeds x 5 sim days x 200 jobs**, plus one job whose deletes are refused, with every
fault kind at once (:func:`~fakes.ocp_sim.soak_faults`): API errors 5 %, lost create replies 10 %,
records 2 reads stale, a controller restart one tick before and one after every
``close - grace``, and a 300 s clock step back each sim day.

The target was 7 sim days. At 7, the draft harness measured 116-127 s a seed at load ~3, about
40 min for all 20. So the days were cut, keeping the seeds and both DST crossings. 6 days would
take about 27 min on an idle machine (its first 7 seeds took 1.15x their 5-day time), which leaves
no room for a loaded one. So the soak runs 5 days, the floor.

Measured at this size (2026-12-03, one core, load ~1): 52-92 s per seed (compressed 68-81 s,
berlin-week 52-62 s, new-york 72-92 s), 23 min 20 s for all 20, peak RSS 84 MiB.

Seeds rotate over three schedules, so the soak also covers two models and both DST changes. Every
berlin-week and new-york seed starts segments after its change (9-42 per seed), and in all but
one (seed 11) pods run across the change itself."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fakes.ocp_sim import COMPRESSED, SOAK_START, explain, run_soak, soak_faults

pytestmark = pytest.mark.stress

LONG_DAYS = 5
LONG_JOBS = 200
LONG_SEEDS = range(20)
#: (name, schedule, start): seed ``s`` soaks ``LONG_SCHEDULES[s % 3]``.
LONG_SCHEDULES: list[tuple[str, dict[str, str], datetime]] = [
    # Four 3-hour windows a day: 20 closes in 5 days, so 40 restarts.
    ("compressed", COMPRESSED, SOAK_START),
    # Weeknights and the whole weekend, two models. It starts on a Friday inside Thursday's
    # night, so a weeknight close comes first, then the weekend stretch (Fri 20:00 CEST to
    # Mon 00:00 CET, 53 h). The 2026-10-25 fall-back lies inside that stretch, and the jobs'
    # last expiry (10-25 18:00 UTC) is after it.
    ("berlin-week", {"tz": "Europe/Berlin", "windows": "mon-fri 20:00-08:00, sat,sun 00:00-24:00",
                     "gpu_caps": "H100=4,A100=2", "grace_s": "600"},
     datetime(2026, 10, 23, tzinfo=UTC)),
    # Three short windows a day and a 300 s grace, across the 2027-03-14 US spring-forward
    # (inside the 01:00-05:00 window: 3 h that night).
    ("new-york", {"tz": "America/New_York", "windows": "01:00-05:00, 09:00-12:00, 17:00-21:00",
                  "gpu_caps": "H100=3", "grace_s": "300"},
     datetime(2027, 3, 10, tzinfo=UTC)),
]


@pytest.mark.parametrize("seed", LONG_SEEDS)
def test_long_soak(seed: int) -> None:
    which = seed % len(LONG_SCHEDULES)
    name, schedule, start = LONG_SCHEDULES[which]
    faults = soak_faults(seed, schedule=schedule, days=LONG_DAYS, start=start)
    found = run_soak(seed, days=LONG_DAYS, jobs=LONG_JOBS, faults=faults, schedule=schedule,
                     start=start, refused=1)
    replay = (f"uv run pytest -m stress 'tests/test_openshift_stress.py::test_long_soak[{seed}]'"
              f" -- i.e. run_soak({seed}, days={LONG_DAYS}, jobs={LONG_JOBS}, faults=soak_faults("
              f"{seed}, schedule=S, days={LONG_DAYS}, start=T), schedule=S, start=T, refused=1)"
              f" with _, S, T = LONG_SCHEDULES[{which}] ({name})")
    assert found == [], explain(seed, found, replay=replay)
