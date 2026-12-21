# Open follow-ups from the multi-provider fleet build (2026-12-20)

Minor findings the task reviews deferred, kept here because the build's ledger was scratch. Each line is
as the controller recorded it at the time. Already fixed later on this branch (so not open):
- the providers validator and the digest-literal test (Task 9);
- the watcher ageing a heartbeat by the later of its own time and the store's (0e4cf85);
- the sweep printing preflight warnings (a6246ea);
- the skill's "every box deletes itself" and the guide's "the watcher is a bound" (dec6b30);
- deploy requiring exactly the keyed providers (8630537);
- reconcile building Salad through `_salad_fleet` (0bab6f6).

Still open from the final review (ruling R26):
- a Salad listing blip on the watcher's last pass refuses a whole Salad submit for that minute,
  and the hint still says "deploy the watcher";
- stale wording at `tests/test_fleet_multi.py:900` and in the comment at `loop.py:1786`;
- teardown detail `remaining: null` when any provider is blind;
- the backend's dead-loop `destroy_round` reads `unknown` for a never-rented provider that cannot
  be listed (a false exit 6, on the safe side);
- spec §7.6 and plan line 329 wording.

Seen live (`l3-watcher.md`, `sha1pow-g3.md`):
- a Vast worker's self-DELETE failed once with `URLError`, cause unknown;
- `backend=auto` fell back to the CPU on RunPod with the default image, cause unknown;
- the lab has no stop-at-first-hit mode for search workloads.

## Deferred minors, verbatim

- Task 2: minor (deferred): no tests for choose_rentals `continue` (decide.py:1046) and _stop_reason all() (:1102) — cheap long-tail vs dear short-tail case; per-machine override sites untested individually (boot-hold :735, dead_launch_rates own allowance, never-ready extension, own tail in leaving/value-release/upgrade/cost_of, _diversify window).
- Task 2: minor (deferred): rent reasons print "(host None)" for host-less offers (decide.py:1050,1772,1793,1822,1850,1893,1897,1941,1947).
- Task 2: minor (deferred): rent_slice_usd public but takes private _Terms (decide.py:597).
- Task 2: minor (deferred → Task 9): FleetSpec.providers unvalidated (empty/unknown/dupes); new fields in Vast-only fleet_spec.json + host_id in state can't be read by an older lab (skew note for docs).
- Task 2: minor (deferred): test_fleet_decide _simulate oracle still card-level gpu_key (~1920) — wrong once sims mix providers.
- Task 3: minor (deferred): fleet_eval callers pass Vast alone (scripts/fleet_eval.py:1573, 2123); fleet_instances/is_fleet_label untested (vast.py:171,542) until Task 6; test_instance_ids_never_collide weak `or`; wording "verify on Vast, RunPod and run" → "Vast and RunPod, then run".
- Task 4: minor (deferred): Salad GPU mismatch leaves no memory → could re-buy the same mismatching class repeatedly (decide.py:2548) — consider per-run (provider, model) counter.
- Task 4: minor (deferred): false "GPU mismatch" log lines on Vast for datacenter/pro cards (A100-SXM4-80GB vs Vast spelling) — log only.
- Task 4: minor (deferred): production RunPod endpoint unpinned by tests and written twice (worker.py:102, onstart.py:129).
- Task 4: minor (deferred): no shell-level test of Salad end path (_RUN_SALAD onstart.py:157-165).
- Task 4: minor (deferred): unopenable lock path reads as "already running" (onstart.py:80) → Salad would loop boots.
- Task 4: minor (deferred → after G1): Salad fetch loop unbounded (boot.py:36); Salad container restart after slice deadline never works again (worker deadline baked in boot.sh, worker.py:714-717).
- Task 4: minor (deferred): RunPod/Salad boot logs only in /var/log/lab-worker.log, not container stdout (onstart.py:172) — providers' log APIs show nothing.
- Task 4: minor (deferred): "the onstart could not be built" text for all providers (loop.py:1831); _TITLES dup of provider_title (onstart.py:175); payload_for branches on fetch_url None (boot.py:90); per-provider tables in 4 modules.
- Task 7: minor (deferred): concurrent deploy deletes newer tagged droplets (add name < $DROPLET_NAME); step-5 doctl list failure silent under process substitution; wheels accumulate in fleet/_watcher/wheels/; failed install only visible as missing heartbeat (README); Persistent=true no-op with OnActiveSec timers; EnvironmentFile values unescaped; START_EPOCH budget includes build time; no test of deletion filter. Also ⚠️: fleet code listing fleet/ must not treat fleet/_watcher/ as a run id (Task 6 check).
- Task 5: minor (deferred): cool-down text always says "(out of stock)" (may be fixed with R17); cool-down count decremented before a catalog read that raises; providers/__init__.py imports lab.fleet.loop (layering; loop_vast_fleet/_loop_vast_client belong in lab.fleet.vast); no test that fleet_instances() raises on partial listing; unused monkeypatch fixture in test_key_never_in_logs; test_aggregate_sweep::test_aggregate_hits_follow_the_csv_inclusion_rules order/timing flake + 6 unshown warnings (track separately).
- Task 7: minor (deferred): README over-long line; watcher_id test leaves r2_helper in sys.modules.
- Task 5: minor (deferred): _forbidden never cleared after a success (per R17); cool-down refusal repeats the (redacted) detail.
- Task 8A: minor (deferred): listing is 1+N calls (use current_state.instance_status_counts; R24 exposure per tick); group with no instances reports group status as state (prefer group:<status>); base.Instance.bills docstring stale; G1 live checklist += DELETE right after accepted STOP refused?, deleted group lingering in list while /instances 404?
- Task 6: minor (deferred): laptop clock >15 min behind looks silent (could take later of body at / LastModified); start-up time vs TimeoutStartSec=50 (measure in G2); heartbeat PUT + fold GET serial at tick start (~2 s); R6 reads all assignments (accepted); overlapping watcher log append (accepted); project slug not compared (accepted, design §7.6.7).
- Task 6: minor (deferred): is_too_young has no upper bound on a future created_at (clamp >1 h ahead → unknown); Vast start_date may reset on restart (holds ≤ 1 more window); deploy.sh timeout message doesn't name "watches no provider".
- Task 10: minor (deferred): no test of the `only` filter for the new passes; protection paths (fleet_unrecorded, unreadable manifest) untested for them; stopped pods (bills false) trigger exit 3 (consider _CLEANUP_FIELDS); runpod_key keeps probing after a timeout (~30 s worst case on submit); Salad reconcile client duplicates _salad_fleet (switch after part B lands); fleet_unrecorded stderr line names only the Vast pass; /v2/billing/balance scope mapping needs live confirmation (G2 checklist). ⚠️ `lab doctor` CLI/MCP have no --providers → Task 9 owns it (R22).
- Task 8: minor (deferred): heartbeat GET uses the loop's long-bounded R2 client (use the short poll client); _scope_seen set before the row check; _spec_providers unused in src; no test that main() passes the spec's pins into build_providers; test_fleet_salad.py:978 124 chars; G1: group listed after async delete while /instances 404 → listing raises until gone.
- Task 10: minor (deferred): redundant stderr line before _blind on a dry run.
- Task 11: minor (deferred): skill's "each box deletes itself within ~10 min (dead-man)" reads as universal (Vast; RunPod via lease; not Salad); stopped RunPod pod disk billing unstated (G2 check).
- Task 11: minor (deferred): "the run's own --budget and the watcher remain the real bounds" (the watcher is not a budget cap — reword in final wave); long single lines.
- Task 9: minor (deferred → final wave candidates): sweep doesn't print non-blocking preflight warns (design §7.6 "sweep warns when the watcher is stale" undelivered; RunPod-only users not told); doctor reports empty *_KEY_FILE as "unset" (4 places decide "provider set up" — one helper); weak digest test (compare a literal pre-change digest); weak key-leak assert; fleet_provider_settings stops at first missing provider; doctor header doesn't name providers; KeyFileError message carries the path.
- R27 fix: implementer (sonnet) 533219c → cherry-picked as c491de1 (worker uv_from_release via urllib + safe single-member tar extract; onstart/tests/data untouched; worker tests 10 pass, packaging 5, ruff/mypy clean). Review (sonnet): Approved, no Critical/Important. Minor (deferred): no tests for dir/hardlink/oversized/corrupt/failed-download members; partial uv.tar.gz / truncated uv-bin/uv left behind (extract to .part + os.replace, unlink archive in finally); release URL `latest` unpinned.
