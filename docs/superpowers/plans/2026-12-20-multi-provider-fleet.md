# Multi-provider fleet (Vast + RunPod + SaladCloud) with a fleet watcher — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `lab sweep --embarrassingly-parallel` run rents on Vast, RunPod and SaladCloud
together under one hard budget. A remote watcher on its own droplet ends every fleet machine whose
controller has gone silent.

**Architecture:**
- A provider protocol in `lab.fleet.providers`. Vast moves behind it unchanged; RunPod and Salad are
  new adapters over plain HTTP.
- `decide.py` stays pure, and Vast-only decisions stay byte-identical. That holds because ids keep
  their native type (Vast ints), every new field is skipped by the pins when at its default, and
  per-type supply is expanded into single-machine offers *before* `decide` sees it.
- The watcher is a pure planner plus a thin I/O shell (`lab.fleet.watch`), run once a minute by a
  systemd timer on a DigitalOcean droplet.

**Tech Stack:**
- Python 3.12, pydantic v2, typer, FastMCP;
- `requests` for HTTP, added explicitly to the `fleet` extra (already installed through vastai-sdk);
- boto3/R2 through `lab.storage.R2Store`;
- doctl + cloud-init for the watcher droplet;
- pytest with fakes, never real services.

**Spec:** `docs/superpowers/specs/2026-12-20-multi-provider-fleet-design.md`, approved
2026-12-20. Read it. Live findings are in `research/19-multi-provider-fleet/`: `runpod.md`,
`salad.md` and `runpod-l1-spike.md`.

## Global Constraints

- **Vast-only runs are byte-identical.** With `--providers vast` (the default), every existing pin
  passes unchanged. Never regenerate `tests/data/fleet_fixed_mode_pin.json` or
  `tests/data/fleet_optimize_mode_pin.json`.
- **Ids keep their native type:**
  - Vast offer, instance and host ids stay `int`.
  - RunPod and Salad ids are provider-prefixed `str`: `runpod:<pod id>`, `salad:<group name>`, and
    offers `runpod:<CLOUD>:<gpu id>@<search stamp>#<k>` /
    `salad:<class uuid>:<priority>@<search stamp>#<k>`. The search stamp is the search's wall time
    in whole seconds, so each search mints fresh ids. `decide` never re-rents an offer id a machine
    already used (`decide.py:878`), and fresh ids keep that rule from blocking a card for good.
  - Every sort over ids uses `id_sort_key` (Task 1). Ints order before strings, so Vast order is
    unchanged.
- **New `FleetSpec` fields are left out of `digest()` while at their default**
  (`providers == ["vast"]`, `salad_priority == "batch"`). Old run digests and priors backfill stay
  valid.
- **Renamed state fields keep their old name as a load alias** (`vast_machine_id` → `host_id`). The
  8 committed snapshots under `research/18-vast-fleet/` must still validate.
- **No account-wide key ever goes on a rented machine.** Machines get pre-signed URLs only. RunPod's
  injected `RUNPOD_API_KEY` is pod-scoped (L1, 2026-12-20) and is the only provider key a worker
  uses.
- **Keys:** `RUNPOD_API_KEY` or `RUNPOD_API_KEY_FILE`; `SALAD_API_KEY` or `SALAD_API_KEY_FILE`, plus
  `SALAD_ORG` and `SALAD_PROJECT`. All come from env or `.env`, and a `_FILE` value expands `~`.
  Never logged: extend `lab.redact` to the `Authorization: Bearer …` and `Salad-Api-Key` header
  forms, and keep every fleet log line going through `_log`/`_err`.
- **Tests never touch real services.**
  - `tests/conftest.py` refuses real RunPod and Salad HTTP sessions, as it refuses Vast through
    `_no_real_cloud_clients`.
  - Fakes live in `tests/fakes/`.
  - Real calls go only in `tests/live/` behind `live_cloud` + `LAB_TEST_LIVE=1`.
- **Gates:**
  - `uv run ruff check` (line length 100) and `uv run mypy --strict src/lab` are clean.
  - `uv run pytest -m packaging` passes (new modules import without the `fleet` extra; `requests`
    is imported inside functions).
  - **Never run `ruff format`.**
- **CLI and MCP stay thin shells over `lab.core.Lab`;** `tests/test_cli_mcp_parity.py` passes.
- **Provider politeness:**
  - Vast calls ≥ 2 s apart (unchanged).
  - RunPod ≤ 180/min (space ≥ 0.35 s).
  - Salad ≤ 240/min (space ≥ 0.25 s).
- **Never act on a resource without the run's fleet label** (`<cluster name>-mNN`) **and its
  `fleet/<run_id>/spec.json` in the bucket.**
- **No live calls, no spending, no push and no release inside any implementer task.** Live gates
  G1–G3 are run by the controller, with the user's go-ahead.

## Review Focus

1. **One provider's search fails (RunPod 5xx, Salad down) while Vast answers.** The run keeps renting
   on the others. Only "every enabled provider unreadable" counts as unreadable. Test in Task 3.
2. **A run directory written by `feat/vast-fleet`** (int ids, `vast_machine_id`, a spec without
   `providers`) still loads in `lab status`, the loop restart path, `fleet_eval` and priors backfill.
   Test in Task 2.
3. **A Salad group that never leaves "allocating"** (no capacity) is destroyed at its provider's
   boot allowance and is never treated as a dead *host*. Salad has no host to strike. Test in Task 8.
4. **A laptop nap longer than 15 min on a Vast-only run.** Workers self-delete, the watcher finds
   nothing to do, and the loop wakes and carries on with money counted once. Test in Task 6.
5. **A key that is missing, a `_FILE` that names nothing, or a RunPod key short of a scope.** The
   run is refused before anything is rented, with the cause named; never a mid-run crash. A key file
   readable by others is only a `lab doctor` warning (spec 7.3). Tests in Tasks 9 and 10.
6. **A long run that replaces RunPod or Salad machines more often than the listed stock.** Offers
   at the type level get fresh ids on every search, so renting `#1` never blocks a later rent of
   the same card for the rest of the run. Test in Task 3.

---

## File structure

| File | Responsibility |
|---|---|
| `src/lab/fleet/providers/__init__.py` | `ProviderSet`, `build_providers(names, *, salad_priority)`, `PROVIDER_NAMES` |
| `src/lab/fleet/providers/base.py` | `Offer`, `RentResult`, `Instance`, `ProviderTraits`, `Provider` protocol, `ListingError`, `id_sort_key`, `model_key`, `read_key` |
| `src/lab/fleet/gpus.py` | canonical GPU names (Vast spelling) ↔ RunPod ids / Salad class names |
| `src/lab/fleet/vast.py` | the Vast adapter (today's `VastFleet`), now implementing `Provider`; re-exports `Offer`/`RentResult` |
| `src/lab/fleet/providers/runpod.py` | the RunPod adapter |
| `src/lab/fleet/providers/salad.py` | the Salad adapter |
| `src/lab/fleet/boot.py` | per-provider bootstrap wrapping (`onstart.py` keeps the Vast template) |
| `src/lab/fleet/watch.py` | the watcher: pure `plan_watch` + `watch_once` shell |
| `deploy/fleet-watcher/` | `deploy.sh`, `cloud-init.yaml.tmpl`, `lab-fleet-watch.service`, `lab-fleet-watch.timer`, `README.md` |
| `tests/fakes/fake_runpod.py`, `tests/fakes/fake_salad.py` | in-memory HTTP fakes shaped like the real APIs |
| `tests/test_fleet_providers.py`, `test_fleet_runpod.py`, `test_fleet_salad.py`, `test_fleet_watch.py`, `test_fleet_watcher_deploy.py`, `test_fleet_multi.py` | new tests |

---

### Task 1: Provider-neutral types and GPU names

**Files:**
- Create: `src/lab/fleet/providers/__init__.py`, `src/lab/fleet/providers/base.py`,
  `src/lab/fleet/gpus.py`, `tests/test_fleet_providers.py`
- Modify:
  - `src/lab/fleet/vast.py`: `Offer` and `RentResult` move to `base.py` and are re-exported here;
    `Offer.from_vast` stays here as a function `offer_from_vast(d) -> Offer | None`, with
    `Offer.from_vast` kept as an alias.
  - `tests/fleet_pin.py`: skip `Offer` fields at their defaults.

**Interfaces:**
- Produces, in `lab.fleet.providers.base`:
  - `Id = int | str`
  - `id_sort_key(x: Id) -> tuple[int, int, str]`: `(0, x, "")` for int, `(1, 0, x)` for str.
  - `model_key(provider: str, gpu_name: str) -> str`: `gpu_name` for `"vast"`, else
    `f"{provider}:{gpu_name}"`.
  - `@dataclass(frozen=True) class Offer`: today's fields in today's order, with
    `offer_id: Id`, `machine_id: Id | None`, then new trailing fields `provider: str = "vast"`,
    `capacity: int = 1`, `tier: str | None = None`, `provider_ref: str | None = None` (the
    provider's own GPU id or class uuid).
  - `@dataclass(frozen=True) class RentResult`: `instance_id: Id | None`, `error: str | None`,
    `refused: bool = False`, `status: int | None = None`, `refuse_offer: bool = False`,
    `stop_provider: str | None = None`.
    - Property `rate_limited` as today.
    - Property `offer_refused` returns `refuse_offer`. The Vast adapter sets `refuse_offer` with
      today's rule (a 4xx other than 429).
  - `@dataclass(frozen=True) class Instance`: `provider: str`, `instance_id: Id`, `label: str`,
    `billed_dph: float | None`, `host_id: Id | None`, `state: str`, `bills: bool` (False only for a
    stopped RunPod pod with no storage), `raw: Mapping[str, object]` (the provider's row, excluded
    from equality; `fleet_eval`'s survivor report copies its fields from here).
  - `@dataclass(frozen=True) class ProviderTraits`: `billing_tail_s: float`, `dead_prior: float`,
    `boot_allowance_s: float`, `min_interval_s: float`, `self_stop: Literal["own_delete", "none"]`,
    `lease_s: float | None` (`None` means no lease; RunPod's is 900).
  - `class ListingError(RuntimeError)`. `VastListingError` becomes a subclass, keeping its name.
  - `Protocol Provider`:
    - `name: str`, `traits: ProviderTraits`
    - `search(*, gpu_names: list[str] | None, disk_gb: int, min_cuda: float | None, dead: DeadHostMemo | None, price_bands: int, max_s: float | None) -> list[Offer]`.
      These are the arguments the loop passes to Vast today (`loop.py:1539-1548`). RunPod and Salad
      ignore `dead` and `price_bands`.
    - `rent(offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload) -> RentResult`.
      Vast passes `boot.script` as its onstart and drops `env`, which is always `{}` today. The five
      direct `rent(...)` calls in `tests/test_fleet_vast.py` change mechanically to `boot=`.
    - `destroy(instance_id: Id) -> Literal["confirmed", "failed", "unknown"]`
    - `instances_for_run(run_id: str, project: str) -> list[Instance]`
    - `fleet_instances() -> list[Instance]`
    - `renew(instance_id: Id, until: datetime) -> bool`
    - `last_search: list[str]`
  - `@dataclass(frozen=True) class BootPayload`: `script: str`, `fetch_url: str | None`. The script
    is the full bootstrap; `fetch_url` is a pre-signed GET of the same script, for providers with
    argument limits.
  - `read_key(env_var: str) -> str | None`: reads `$ENV` or the file in `$ENV_FILE`, stripped.
    `None` when neither is set. Raises `KeyFileError` when `_FILE` names a missing or unreadable
    file.
- Produces, in `lab.fleet.gpus`:
  - `canonical(provider: str, raw: str) -> str`
  - `runpod_id(canonical_name: str) -> str | None`
  - `salad_matches(canonical_name: str, class_name: str) -> bool`
  - `is_cuda_gpu(provider: str, raw: str) -> bool`

- [ ] **Step 1: Write the failing tests** in `tests/test_fleet_providers.py`:
  - `test_id_sort_key_orders_ints_like_ints_and_before_strings`:
    `sorted([10, 9, "runpod:a"], key=id_sort_key) == [9, 10, "runpod:a"]`.
  - `test_model_key_is_bare_for_vast`: `model_key("vast", "RTX 4090") == "RTX 4090"`;
    `model_key("salad", "RTX 4090") == "salad:RTX 4090"`.
  - `test_canonical_names`:
    - `canonical("runpod", "NVIDIA GeForce RTX 4090") == "RTX 4090"`;
    - `canonical("salad", "RTX 4090 (24 GB)") == "RTX 4090"`;
    - `canonical("salad", "RTX 4090 Laptop (16 GB)") == "RTX 4090 Laptop"`;
    - `canonical("salad", "RTX 4090 D (24 GB)") == "RTX 4090 D"`;
    - the 4080 SUPER spelling equals whatever Vast spells it in the committed priors and research
      data. Check `research/18-vast-fleet/**/rates*.jsonl` and `preview.json`, and pin that
      spelling in the test.
  - `test_amd_and_buckets_are_not_cuda`: `is_cuda_gpu("salad", "AMD RX 7900 XTX (24GB)") is False`;
    `is_cuda_gpu("salad", "Stable Diffusion Compatible") is False`;
    `is_cuda_gpu("salad", "GTX 1070, 1080, 1080Ti (8 GB)") is False` (a multi-model class).
  - `test_read_key_env_file_and_missing`: env wins; `_FILE` expands `~` (use `monkeypatch` HOME and
    `tmp_path`); a missing file raises `KeyFileError`; nothing set returns `None`.
  - `test_vast_offer_defaults_keep_pin_shape`: `canon_actions` on a Rent of a default Vast `Offer`
    gives exactly the JSON it gave before. Compare with a literal string captured from the current
    code **before** changing it (Step 2).
- [ ] **Step 2: Capture the literal** for the last test by running today's `canon_actions` on
  `_offer()` from `tests/test_fleet_decide.py`, then run the tests. Expected: FAIL (modules missing).
- [ ] **Step 3: Implement** `base.py`, `gpus.py` and `providers/__init__.py`
  (`PROVIDER_NAMES = ("vast", "runpod", "salad")`, `ProviderSet = dict[str, Provider]`). Then make
  the `vast.py` re-exports, and make `tests/fleet_pin.py` skip `provider == "vast"`,
  `capacity == 1`, `tier is None` and `provider_ref is None` inside a nested `offer`.
- [ ] **Step 4: Run.** `uv run pytest tests/test_fleet_providers.py tests/test_fleet_vast.py tests/test_fleet_decide.py tests/test_fleet_optimize.py -q`.
  Expected: all PASS, with the pins unchanged.
- [ ] **Step 5: Commit** `feat(fleet): provider-neutral offer/instance types and GPU names`.

### Task 2: Neutral ids, provider and per-provider traits in state and decisions

**Files:**
- Modify:
  - `src/lab/fleet/model.py`: `MachineRecord`, `FleetState`, `FleetSpec`, `MachineStatus`
  - `src/lab/fleet/decide.py`: id sets and sorts, host dedup, model keys, `apply_action`,
    `adopt_instance`, `Observation`
  - `src/lab/fleet/predict.py`: rates and dead prior by model key and trait
  - `src/lab/fleet/priors.py`: `gpu_key` → model key
  - `scripts/fleet_eval.py`: `_machine_for_target` for str ids
- Test: `tests/test_fleet_model.py`, `tests/test_fleet_decide.py`, `tests/test_fleet_multi.py`
  (new)

**Interfaces:**
- Consumes: `Id`, `id_sort_key` and `model_key` (Task 1).
- Produces:
  - `MachineRecord`: `provider: str = "vast"`; `host_id: Id | None`, with load aliases
    `host_id`/`vast_machine_id` and serialized as `host_id`; `instance_id: Id | None`;
    `offer_id: Id`; `billing_tail_s: float | None = None` and `boot_allowance_s: float | None = None`,
    where `None` means the spec's value.
  - `FleetState.refused_offer_ids: list[Id]`, sorted by `id_sort_key`.
  - `FleetSpec`: `providers: list[str] = ["vast"]`; `salad_priority: Literal["batch", "low",
    "medium", "high"] = "batch"`. `digest()` drops each while it equals its default.
  - `MachineStatus.gpu_name: str | None = None`.
  - `Observation.instances_alive: Set[Id]`, `instance_keys: Mapping[Id, str]`.
  - `decide.Rent` carries `offer.provider`.
  - `decide(..., traits: Mapping[str, ProviderTraits] | None = None)` and
    `apply_action(..., instance_id: Id | None = None, traits: Mapping[str, ProviderTraits] | None = None)`:
    new keywords; `None` means Vast-only, today's behaviour.
  - `apply_action` writes `provider` and `host_id`. It writes the provider's
    `billing_tail_s`/`boot_allowance_s` from `traits` only when the provider is not `"vast"`, so Vast
    records stay byte-equal.

- [ ] **Step 1: Write the failing tests.**
  - `test_fleet_model.py::test_old_state_snapshot_loads`: every committed
    `research/18-vast-fleet/**/fleet_state.json` validates as `FleetState`, and each machine has
    `provider == "vast"` and an int `host_id`.
  - `test_fleet_model.py::test_spec_digest_unchanged_by_new_defaults`: a `FleetSpec` built with the
    old fields has the same digest as before, pinned as a literal captured first.
    `providers=["vast","salad"]` changes it.
  - `test_fleet_model.py::test_machine_tail_override`: a machine with `billing_tail_s=1860` is
    charged 1860 s of tail after it ends; a machine with `None` uses the spec's 600.
  - `test_fleet_multi.py::test_host_dedup_is_per_provider`: a Vast offer with `machine_id=7` and a
    Salad offer with `machine_id=None` are both eligible after a Vast machine on host 7 was rented.
    A second Vast offer on host 7 is not.
  - `test_fleet_multi.py::test_mixed_ids_sort_and_refuse`: `refused_offer_ids` holding
    `[12, "runpod:COMMUNITY:x#1"]` round-trips through JSON and sorts without `TypeError`.
  - `test_fleet_multi.py::test_rates_are_per_provider`: measured RTX 4090 rates on Vast never count
    as a measurement for `salad:RTX 4090` (`Predictor.rate_for` returns unmeasured).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Replace every `int` id annotation and `int(...)` coercion in `model.py`, `decide.py` and
    `predict.py` with `Id`, and every sort on ids with `id_sort_key`. The coupling sites are
    `decide.py` `_eligible_split`, `choose_rentals`, `_upgrade`, `_value_order`, `_speed_order`,
    `_ceiling_skip`, `_fill`, `_optimize_rentals` (`take`, empty-fleet rent), `apply_action`,
    `adopt_instance` and `apply_observation`.
  - Host dedup uses the set `{(m.provider, m.host_id)}` and skips offers whose `machine_id is None`.
  - Every place keyed by `gpu_name` keys by `model_key(o.provider, o.gpu_name)` instead: price refs,
    the R36 diversify, spread/prior/explore order, `Predictor.predict`/`rate_for`/
    `dead_launch_rates`, and `priors.run_rates`.
  - `Decision.numbers` gets `offer_id`/`instance_id` only when the id is an int. A str id goes in
    the reason text only.
  - The dead prior for a non-Vast model comes from that provider's trait.
- [ ] **Step 4: Run** the five fleet test modules plus `tests/test_fleet_eval.py` and
  `tests/test_fleet_priors.py`. Expected: all PASS, pins unchanged.
- [ ] **Step 5: Commit** `feat(fleet): neutral ids and per-provider traits in state and decisions`.

### Task 3: The loop and backend drive a set of providers

**Files:**
- Modify:
  - `src/lab/fleet/vast.py`: `VastFleet` implements `Provider`; `instances_for_run` and
    `fleet_instances` return `list[Instance]`, built by a new `instance_from_vast(row) -> Instance`
    (`billed_dph` is today's `VastFleet.billed_dph(row)`, `host_id` is `row["machine_id"]`);
    `name="vast"`; `traits` are the current constants exactly. The one existing loop test that
    monkeypatches `instances_for_run` with raw rows (`test_fleet_loop.py:3034-3056`) wraps them in
    `instance_from_vast`. That is the only edit allowed to existing loop tests.
  - `src/lab/fleet/loop.py`: `FleetLoop.__init__`/`run_loop` take `providers: ProviderSet`. The old
    `vast=` keyword maps to `{"vast": vast}`, for existing tests. Changes are in `_list`, `_observe`,
    `_place`, `_current_offers`, `_rent`, `_apply`, `_strike`, `_finalize` and `main`.
  - `src/lab/backends/fleet.py`: `destroy_round` and the dead-loop rounds span `spec.providers`.
    This is also `lab cancel`'s path when the loop is dead (spec 7.7: cancel destroys on every
    provider). `teardown_verdict` takes `dict[Id, str]`.
  - `scripts/fleet_eval.py`: `check_survivors` spans providers.
- Test: `tests/test_fleet_loop.py` (existing; must pass unchanged); `tests/test_fleet_multi.py`
  (simulated two-provider world).

**Interfaces:**
- Consumes: `Provider`, `Instance`, `RentResult.stop_provider`, `ProviderTraits` (Task 1), and the
  model fields (Task 2).
- Produces: `run_loop(run_id, *, providers: ProviderSet | None = None, vast: VastFleet | None = None, …)`
  (exactly one of the two); `providers.build_providers(names: list[str], *, salad_priority: str) -> ProviderSet`,
  used by `loop.main` and `backends/fleet.py`.

- [ ] **Step 1: Write the failing tests** in `tests/test_fleet_multi.py`. Add a `FakeProvider` (in
  the test module) implementing the protocol in memory on the `World` clock, with per-type offers
  expanded to `capacity` copies.
  - `test_two_provider_run_succeeds`: Vast `FakeVast` + a `FakeProvider("runpod")` run a 6-task
    fixed run to `succeeded`; both providers rented; every machine destroyed at the end.
  - `test_one_provider_search_failing_keeps_the_others` (Review Focus 1): the second provider's
    `search` raises every tick; the run still rents on Vast and succeeds. No
    "can rent nothing" end.
  - `test_stop_provider_stops_only_that_provider`: the second provider answers
    `RentResult(refused=True, stop_provider="409 cap")`; the decisions log carries a `skip` naming
    it, there are no more rents there, and Vast continues.
  - `test_lease_renewed_each_scheduled_tick`: `FakeProvider(lease_s=900)` records `renew` calls
    once per live machine per scheduled tick, and none on hand-off ticks.
  - `test_instance_ids_never_collide`: a Vast int id `5` and a provider id `"runpod:5"` are tracked
    as two machines.
  - `test_type_level_offers_rent_more_than_capacity_over_a_run` (Review Focus 6): the second
    provider lists one card with `capacity=1` and its machines die after one task each. Over a
    6-task run it is rented more than once, because each search mints fresh offer ids.
  - `test_cancel_with_dead_loop_destroys_on_every_provider`: `backends/fleet.py`'s destroy round
    destroys the run's machines on both providers and reports one combined verdict.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Searches run provider by provider. Each provider's failure is logged and leaves out only its
    offers; offers are unreadable only when every provider failed.
  - Rents dispatch by `offer.provider`.
  - `stop_provider` removes the provider from this run's rentable set. That set is kept in loop
    memory and also in `FleetState.stopped_providers: dict[str, str]`, a new field with an empty
    default, so a restart keeps it.
  - Renew leases on scheduled ticks for providers whose `traits.lease_s` is set, to
    `now + traits.lease_s`.
  - The listing is the union of `instances_for_run` over providers. One provider's `ListingError`
    makes the whole listing unreadable this tick: the R24 rule holds per run, not per provider.
  - `_strike` records `machine_key(provider, host)` only when `host_id` is not None.
- [ ] **Step 4: Run** `tests/test_fleet_loop.py tests/test_fleet_backend.py tests/test_fleet_multi.py tests/test_fleet_eval.py`.
  Expected: all PASS, and the existing loop tests untouched.
- [ ] **Step 5: Commit** `feat(fleet): the loop rents across a set of providers`.

### Task 4: Per-provider bootstrap and worker self-stop

**Files:**
- Create: `src/lab/fleet/boot.py`
- Modify:
  - `src/lab/fleet/worker.py`: `--provider`; `end_rental` dispatch; `SCRUBBED_ENV` gains
    `RUNPOD_API_KEY`; status carries `gpu_name`.
  - `src/lab/fleet/onstart.py`: `bye()` is per provider.
  - `src/lab/fleet/loop.py`: `_onstart` → `boot.payload_for(provider, …)`; the GPU check on the
    first status.
- Test: `tests/test_fleet_worker.py`, `tests/test_fleet_multi.py`

**Interfaces:**
- Produces:
  - `boot.payload_for(provider: str, *, worker_url: str, worker_args: list[str], fetch_url: str | None) -> BootPayload`.
    - Vast: today's `build_onstart` output, byte-equal.
    - RunPod: the same script, with `bye()` calling `DELETE https://api.runpod.io/v2/pods/$RUNPOD_POD_ID`
      with `Authorization: Bearer $RUNPOD_API_KEY`. Done on 204 or 404.
    - Salad: the same script with `bye()` = `exit 1`, and `fetch_url` set.
  - `boot.salad_command(fetch_url: str) -> list[str]`: `["bash", "-c", <fetch-and-exec>]`, each
    element ≤ 1000 chars. It tries `curl`, then `wget`, then `python3`.
  - `MAX_BOOT_BYTES = {"vast": 12000, "runpod": 90000, "salad": 1000}`. Salad's limit applies to
    the command argument; its full script lives in R2 at `FleetStore.boot_key(m)` =
    `fleet/<run>/machines/<m>/boot.sh`.

- [ ] **Step 1: Write the failing tests.**
  - `test_fleet_worker.py::test_runpod_end_deletes_own_pod`: run the worker subprocess against a
    local HTTP server standing in for `api.runpod.io`. The base URL comes from a test-only env
    `LAB_FLEET_RUNPOD_API`, which `SCRUBBED_ENV` also scrubs. Assert one `DELETE /v2/pods/<id>`
    with the Bearer from `RUNPOD_API_KEY`, then exit.
  - `test_fleet_worker.py::test_runpod_key_scrubbed_from_task_env`: the task's environment has no
    `RUNPOD_API_KEY`.
  - `test_fleet_worker.py::test_status_reports_gpu_name`: with `LAB_FLEET_GPU_NAME_CMD` (test hook)
    printing `NVIDIA GeForce RTX 4090`, the status JSON carries it.
  - `test_fleet_multi.py::test_salad_gpu_mismatch_ends_machine_only_on_salad`: a first status with a
    mismatching `gpu_name` ends a Salad machine (reason contains `GPU mismatch`), and only logs for
    Vast and RunPod.
  - `test_fleet_multi.py::test_boot_sizes`: the Vast payload is byte-equal to `build_onstart`; the
    Salad command elements are ≤ 1000 chars with a 600-char URL; the RunPod script is ≤ 90000.
  - `test_fleet_worker.py::test_boot_rerun_starts_no_second_worker` (spec 7.5: the bootstrap must
    not double-run anything when re-run): running the RunPod/Salad script twice while the first
    worker lives starts one worker. The script takes a lock with `flock` on
    `/tmp/lab-fleet-worker.lock`, and a second run waits on the first worker instead of starting
    another.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** as in the Interfaces. Compare GPU names with `gpus.canonical(provider, reported)`
  against the record's `gpu_name`.
- [ ] **Step 4: Run** `tests/test_fleet_worker.py tests/test_fleet_multi.py tests/test_fleet_loop.py`.
  Expected: PASS.
- [ ] **Step 5: Commit** `feat(fleet): per-provider bootstrap and self-stop`.

### Task 5: RunPod adapter

**Files:**
- Create: `src/lab/fleet/providers/runpod.py`, `tests/fakes/fake_runpod.py`,
  `tests/test_fleet_runpod.py`
- Modify:
  - `tests/conftest.py`: refuse a real RunPod session outside `live_cloud`.
  - `pyproject.toml`: `requests` in the `fleet` extra.
  - `src/lab/redact.py`: Bearer and Salad header forms.

**Interfaces:**
- Consumes: Task 1 types, `gpus`, `read_key("RUNPOD_API_KEY")`.
- Produces: `RunPodProvider(session: Any | None = None, *, clock=time.monotonic, sleep=time.sleep, wall=utcnow)`,
  implementing `Provider`, plus:
  - `RUNPOD_API = "https://api.runpod.io/v2"`
  - `OUT_OF_STOCK_DETAIL = "There are no longer any instances available with the requested specifications. Please refresh and try again."`
  - `CAPACITY = {"LOW": 1, "MEDIUM": 2, "HIGH": 4}`
  - `traits = ProviderTraits(billing_tail_s=300, dead_prior=0.15, boot_allowance_s=900, min_interval_s=0.35, self_stop="own_delete", lease_s=900)`.
    These are my calls and L4 re-measures them; the docstring says so.

- [ ] **Step 1: Write the failing tests** in `tests/test_fleet_runpod.py`, against `FakeRunPod`.
  `FakeRunPod` serves the routes the adapter uses with the shapes from the v2 OpenAPI spec and
  `runpod-l1-spike.md`. Catalog responses use `{"gpus": [...]}` with `price.{community,secure}`
  and `availability`; the pod list uses `{"pods": [...], "pagination": {...}}`.
  - `test_search_skips_zero_price_none_stock_and_amd`: Secure RTX 3070 at price 0 → no offer; NONE
    → no offer; AMD → no offer.
  - `test_search_expands_capacity`: Community RTX 4090 LOW → 1 offer; Secure HIGH → 4 offers, with
    ids `runpod:SECURE:NVIDIA GeForce RTX 4090#1..#4`, `dph_total` = list price,
    `gpu_name == "RTX 4090"`, `machine_id is None`.
  - `test_rent_body`: the POST body has `name == label`, `cloud`, `gpu == {"id": ..., "count": 1}`,
    `restarts == {"policy": "NEVER", "terminateOnExit": True}`, a `stopAt` 900 s ahead, no
    `mounts`, and an `Idempotency-Key` header of `f"{label}-{token}"`, where `token` is fresh for
    each `rent()` call. The image ENTRYPOINT is overridden so bash runs the script as PID 1.
  - `test_rent_retries_once_with_same_key_after_timeout`: the first POST times out after the fake
    has created the pod. The adapter's one retry uses the same key and gets the same pod; exactly
    one pod exists. A second timeout gives `refused=False, instance_id=None` (unknown, adopted by
    label later, as on Vast).
  - `test_out_of_stock_cools_down`: a 400 with `OUT_OF_STOCK_DETAIL` gives
    `refused=True, refuse_offer=False, stop_provider=None`. The next two searches omit that
    (type, cloud). Repeats double the cool-down, capped at 1800 s.
  - `test_other_400_and_422_stop_provider`: `stop_provider` names the status and detail.
  - `test_402_and_409_stop_provider`.
  - `test_5xx_and_timeout_are_unknown`: `refused=False, instance_id=None`.
  - `test_destroy_204_and_404_confirmed_else_failed_or_unknown`.
  - `test_list_paginates_and_filters_label_and_raises_on_partial` (R24).
  - `test_stopped_pod_bills_false`: an EXITED pod lists with `bills=False`.
  - `test_renew_patches_stop_at`.
  - `test_key_never_in_logs`: force an error; neither `last_search` nor any raised text contains the
    key.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** with `requests` imported inside functions. Every request gets one
  attempt, except create's single same-key retry after a timeout or 5xx. Space calls ≥ 0.35 s, and
  keep the cool-downs in adapter memory keyed by `(gpu id, cloud)`.
- [ ] **Step 4: Run** `tests/test_fleet_runpod.py` and `uv run pytest -m packaging`. Expected:
  PASS.
- [ ] **Step 5: Commit** `feat(fleet): RunPod provider`.

### Task 6: Watcher core, loop heartbeat and watcher-log fold-in

**Files:**
- Create: `src/lab/fleet/watch.py`, `tests/test_fleet_watch.py`
- Modify:
  - `src/lab/fleet/coord.py`: keys `loop_heartbeat_key()`, `watcher_log_key()`, and
    `WATCHER_HEARTBEAT_KEY = "fleet/_watcher/heartbeat.json"`.
  - `src/lab/fleet/loop.py`: write the heartbeat before the first rent and every scheduled tick;
    fold `watcher_log.jsonl` in each scheduled tick.
  - `src/lab/cli.py`: a new `fleet_app`, with `lab fleet watch --once --providers …`.
  - `src/lab/core.py`: `Lab.fleet_watch_once(providers: list[str]) -> dict`.
  - `tests/test_cli_mcp_parity.py`: `fleet` on `CLI_ONLY_COMMANDS`.

**Interfaces:**
- Produces:
  - `parse_fleet_label(label: str) -> tuple[str, int] | None`: `(run_id, index)` only for
    `<cluster name>-mNN`, using `lab.backends.skypilot.parse_cluster_name`.
  - `@dataclass RunView`: `run_id: str`, `spec_exists: bool`, `heartbeat_at: datetime | None`,
    `spec_written_at: datetime | None`.
  - `plan_watch(now: datetime, runs: Mapping[str, RunView], instances: Sequence[Instance], *, silent_after_s: float = 900) -> WatchPlan`,
    with `WatchPlan.destroy: list[Instance]` and `WatchPlan.unattributed: list[Instance]`.
  - `watch_once(r2: R2Store, providers: ProviderSet, *, now: Callable[[], datetime], coverage: dict) -> dict`.
    It writes the watcher heartbeat (`at`, `lab_version`, `bucket`, `providers`, `salad_org`,
    `salad_project`), destroys, and appends `{"at", "instance_id", "provider", "label", "outcome"}`
    lines to `fleet/<run>/watcher_log.jsonl`.

- [ ] **Step 1: Write the failing tests.**
  - `test_acts_only_after_15_min`: a heartbeat 899 s old → nothing; 901 s → destroy that run's
    billing instances.
  - `test_missing_heartbeat_with_old_spec_is_silent`: a missing heartbeat counts as silent only when
    `spec.json` is older than 900 s.
  - `test_never_touches_unproven_labels`: a fleet-shaped label with no `spec.json` → `unattributed`;
    a SkyPilot name `lab-break-hashes-20261217-101010-abc123` → neither list.
  - `test_stopped_runpod_pod_does_not_trigger_but_is_cleaned`: a `bills=False` instance alone does
    not make a run actionable. When the run is actionable it is destroyed too.
  - `test_unreadable_r2_or_provider_does_nothing_this_minute`.
  - `test_loop_folds_watcher_log_and_carries_on` (Review Focus 4): a simulated Vast-only run.
    Freeze the loop for 20 min of world time, during which workers self-delete. A watcher pass
    finds nothing, then the loop resumes, finishes `succeeded`, and charges each machine once.
    A second variant has one worker whose self-delete fails: the watcher destroys it, the loop
    records `destroyed by the fleet watcher` and carries on.
  - `test_heartbeat_written_before_first_rent`: in the simulated world, the
    `loop_heartbeat.json` PUT precedes the first `rent` call.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** The watcher lists each provider once
  (`Provider.fleet_instances()`), groups by `parse_fleet_label`, reads only the runs that have
  billing instances, and destroys with each provider's own `destroy`.
- [ ] **Step 4: Run** `tests/test_fleet_watch.py tests/test_fleet_loop.py tests/test_cli_mcp_parity.py`.
  Expected: PASS.
- [ ] **Step 5: Commit** `feat(fleet): the fleet watcher core`.

### Task 7: Watcher droplet deploy

**Files:**
- Create: `deploy/fleet-watcher/deploy.sh`, `cloud-init.yaml.tmpl`, `lab-fleet-watch.service`,
  `lab-fleet-watch.timer`, `README.md`, and `tests/test_fleet_watcher_deploy.py`.

**Interfaces:**
- Consumes: `lab fleet watch --once` (Task 6).
- `deploy.sh [--dry-run]`:
  - Builds the wheel (`uv build --wheel`) and uploads it to R2 at `fleet/_watcher/wheels/<name>`.
  - Pre-signs a 1 h GET for it.
  - Renders cloud-init with the R2 settings, the Vast, RunPod and Salad keys (base64), the Salad org
    and project, and the wheel URL.
  - Creates the droplet `lab-fleet-watcher-<utc stamp>` (`s-1vcpu-1gb`, `ubuntu-24-04-x64`, tag
    `lab-fleet-watcher`).
  - Waits ≤ 10 min for a fresh `fleet/_watcher/heartbeat.json` whose `lab_version` is the wheel's.
  - Then deletes the older `lab-fleet-watcher` droplets.
  - Keys are read from the same places `lab` reads them; Vast's comes from
    `~/.config/vastai/vast_api_key`, as the scheduler deploy does.
  - Nothing secret is echoed; `--dry-run` prints the doctl command with secrets masked.
- Cloud-init installs the wheel with the `fleet` extra (`uv pip install "<wheel>[fleet]"` into a
  venv at `/opt/lab-fleet-watcher`), because the watcher needs `vastai-sdk`, `boto3` and `requests`.
- The timer runs the service every 60 s with `Persistent=true`. The service runs
  `lab fleet watch --once --providers vast,runpod,salad` from the installed venv, with
  `TimeoutStartSec=50`.

- [ ] **Step 1: Write the failing tests**, in Python, with no network:
  - `test_template_renders_without_unfilled_vars`;
  - `test_secrets_only_base64_in_user_data` (the raw fake key never appears; its base64 does);
  - `test_dry_run_masks_secrets` (run `deploy.sh --dry-run` with `doctl`, `uv` and `lab` stubbed on
    `PATH` through `tmp_path`; the output has no fake key);
  - `test_service_command_pinned` (the `ExecStart` line equals the tested `lab fleet watch` command
    line, like `tests/test_deploy_cli_contract.py`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, following `deploy/scheduler/deploy.sh` and its `cloud-init.yaml.tmpl`
  for structure, base64 secrets and the doctl calls.
- [ ] **Step 4: Run** `tests/test_fleet_watcher_deploy.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(deploy): fleet watcher droplet`.

### Gate G1 (controller, live; needs the Salad project name and the user's go-ahead): Salad spike L2

This is not an implementer task: the controller runs it with throwaway scripts in the scratchpad.
It uses one or two `batch` container groups on the cheapest NVIDIA class, image
`python:3.12-slim`. It answers:
- `restart_policy: never` with exit 0, and with exit 1: does the instance stop, and does the group
  reach `succeeded`/`stopped`?
- The stop → instance-gone latency.
- Allocation and download time.
- The instance fields (machine id, state names).
- Whether the group name rules accept our labels.
- The user reads the billing-end time off the portal.

Write `research/19-multi-provider-fleet/salad-l2-spike.md`, then fill Task 8's `restart_policy`
and `billing_tail_s` from it before dispatching Task 8.

### Task 8: Salad adapter and the watcher gate

**Files:**
- Create: `src/lab/fleet/providers/salad.py`, `tests/fakes/fake_salad.py`,
  `tests/test_fleet_salad.py`
- Modify:
  - `tests/conftest.py`: refuse a real Salad session.
  - `src/lab/fleet/loop.py`: the Salad gate in `_current_offers`.

**Interfaces:**
- Consumes: Task 1 types, `gpus`, `read_key("SALAD_API_KEY")`, `SALAD_ORG`, `SALAD_PROJECT`, the
  watcher heartbeat (Task 6).
- Produces: `SaladProvider(session=None, *, priority: str, clock=…, sleep=…)`, implementing
  `Provider`, plus:
  - `SALAD_API = "https://api.salad.com/api/public"`
  - `AVAILABILITY_TTL_S = 300`
  - `traits = ProviderTraits(billing_tail_s=<900 + 960, or L2's stop latency + 960>, dead_prior=0.3, boot_allowance_s=2700, min_interval_s=0.25, self_stop="none", lease_s=None)`
  - `RESTART_POLICY = <from G1>`
- Group resources: `cpu: 2`, `memory: 4096`, `gpu_classes: [<one uuid>]`,
  `storage_amount: disk_gb * 1024**3`, `replicas: 1`, `priority`, `autostart_policy: true`, and
  `command` from `boot.salad_command`. These are my calls; raise them only if L2 shows allocation
  failing.
- `billed_dph` is the class price at the run's priority (Salad has no spend API).
- Loop gate: `watcher_covers(hb: dict | None, *, now, bucket, salad_org, salad_project) -> str | None`
  returns the reason to leave Salad out, or `None`. A heartbeat ≥ 300 s old, or one that doesn't
  cover the run, gives a reason. The loop then removes Salad offers and records a `skip` decision.

- [ ] **Step 1: Write the failing tests.**
  - `test_search_classes_prices_and_availability`: AMD, `Stable Diffusion Compatible` and
    multi-model classes skipped; a laptop class keeps its own canonical name; capacity is
    min(available at priority, quota left), expanded to single offers; availability is read once
    per class per 300 s.
  - `test_rent_creates_one_group_per_machine` (name = label, one class, `replicas: 1`, no secret
    env).
  - `test_command_fits_limits`.
  - `test_destroy_stops_then_deletes`.
  - `test_list_filters_label_and_raises_on_failure`.
  - `test_never_allocating_group_is_destroyed_at_boot_allowance_and_not_struck` (Review Focus 3, in
    the simulated world using `FakeSalad`).
  - `test_gate_drops_salad_without_a_covering_watcher` (stale, other bucket, other project, missing:
    each gives a `skip` with its reason; a covering fresh heartbeat lets offers through).
  - `test_key_never_in_logs`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_fleet_salad.py tests/test_fleet_multi.py` and
  `uv run pytest -m packaging`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(fleet): SaladCloud provider behind a covering watcher`.

### Task 9: CLI, MCP, validation and status

**Files:**
- Modify:
  - `src/lab/cli.py` (`sweep`: `--providers`, `--salad-priority`)
  - `src/lab/mcp_server.py` (`sweep`: `providers`, `salad_priority`)
  - `src/lab/core.py` (`validate_fleet_sweep`, `Lab._sweep_fleet`, `fleet_resources`)
  - `src/lab/fleet/model.py` (`FleetRuntime.providers: dict[str, ProviderRuntime] = {}`, with
    `ProviderRuntime(machines_live: int, machines_total: int, spent_usd: float)`)
  - `src/lab/backends/fleet.py` (the status mirror)
  - `tests/test_fleet_cli.py`
  - `tests/test_cli_mcp_parity.py` (only if a default differs)

**Interfaces:**
- `--providers` takes a comma list, default `vast`, validated against `PROVIDER_NAMES`.
- `--salad-priority` takes `batch|low|medium|high`, default `batch`. It is only valid when `salad`
  is in `--providers`.
- Validation refuses (as `validate_fleet_sweep` refuses today) a provider whose key `read_key`
  returns `None` or raises, and `salad` without `SALAD_ORG`/`SALAD_PROJECT`. The message names the
  variable to set.
- The confirm text lists the providers. `fleet_resources` writes `cloud: "vast"` only for Vast-only
  runs, otherwise `"multi"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_providers_default_is_vast_and_spec_unchanged` (digest equal to before);
  - `test_unknown_provider_refused`;
  - `test_missing_key_refused_before_anything_rented` (Review Focus 5: no backend submit called);
  - `test_key_file_that_names_nothing_refused` (`RUNPOD_API_KEY_FILE` pointing at a missing file);
  - `test_salad_priority_requires_salad`;
  - `test_mcp_sweep_has_provider_params` (extend `FLEET_PARAMS`);
  - `test_status_shows_per_provider_breakdown`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_fleet_cli.py tests/test_cli_mcp_parity.py tests/test_fleet_backend.py`.
  Expected: PASS.
- [ ] **Step 5: Commit** `feat(fleet): --providers and --salad-priority`.

### Task 10: Doctor and reconcile

**Files:**
- Modify: `src/lab/doctor.py`, `src/lab/core.py` (`reconcile`)
- Test: `tests/test_doctor.py` (or the existing doctor test module), `tests/test_reconcile*.py` (the
  existing module that covers the Vast fleet pass)

**Interfaces:**
- **Doctor:**
  - `check_runpod_key`: present; a `_FILE` readable by group or others is a warning, not a block
    (spec 7.3); scopes probed with read-only GETs
    `/v2/pods?limit=1`, `/v2/catalog/gpus?product=POD&include=AVAILABILITY` and
    `/v2/billing/balance`. A 403 names the missing scope and is a definitive negative.
  - `check_salad_key`: `GET /organizations/{org}/quotas` and `GET …/projects/{project}/containers`.
  - `check_fleet_watcher`: heartbeat age, and whether its coverage matches.
  - A check that cannot answer is `skip`. They run in the `"fleet"` registry only for providers in
    `--providers`; `preflight("fleet", providers=…)`.
- **Reconcile:** two passes, `runpod_pass` and `salad_pass`, over `Provider.fleet_instances()`.
  They use the same ownership proof as the Vast fleet pass (the job in this `runs/` or the index,
  the job terminal). Report keys are additive: `runpod_pass`, `salad_pass`, `runpod_orphans`,
  `salad_orphans`, `runpod_destroyed` and `salad_destroyed`. Outcomes go into `destroy_outcomes`,
  and exit 5 applies.

- [ ] **Step 1: Write the failing tests:**
  - `test_runpod_key_missing_scope_blocks` (Review Focus 5);
  - `test_runpod_key_file_mode_warns` (status `warn`, never `fail`);
  - `test_salad_quota_unreadable_is_skip`;
  - `test_watcher_stale_reported`;
  - `test_reconcile_runpod_orphan_destroyed_only_when_owned`;
  - `test_reconcile_salad_other_project_never_destroyed`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the doctor and reconcile modules. Expected: PASS.
- [ ] **Step 5: Commit** `feat(fleet): doctor and reconcile cover RunPod and Salad`.

### Task 11: Docs and scaffolding

**Files:**
- Create: `docs/guides/fleet.md`. It covers all three providers, the watcher, keys and scopes, the
  Salad prepaid-balance advice and the laptop-on caveat. Move the content of `vast-fleet.md` into
  it.
- Modify:
  - `docs/guides/vast-fleet.md`, which becomes a one-paragraph pointer;
  - the `CLAUDE.md` fleet paragraph;
  - `.env.example` placeholders `RUNPOD_API_KEY_FILE=`, `SALAD_API_KEY_FILE=`, `SALAD_ORG=` and
    `SALAD_PROJECT=`;
  - the `src/lab/_scaffold/` skill text wherever it describes fleets;
  - `docs/COMPATIBILITY.md`, if it lists `FleetSpec` or the manifest's fleet block.
- [ ] **Step 1: Write** the docs and check that every command line in them parses with
  `uv run lab sweep --help`.
- [ ] **Step 2: Run** `uv run pytest -q -m "not packaging and not stress"` and
  `uv run pytest -m packaging`. Expected: PASS.
- [ ] **Step 3: Commit** `docs(fleet): multi-provider fleet guide`.

### Gate G2 (controller, live; user go-ahead): watcher and a three-provider mini fleet (L3)

1. Run `deploy/fleet-watcher/deploy.sh`, and see its heartbeat with full coverage.
2. Start a fixed-mode run with `--providers vast,runpod,salad`, one machine each, a $2 budget and
   the modmult workload.
3. Once all three are working, SIGKILL the laptop loop.
4. Check that:
   - the watcher destroys every machine within 15 min + 60 s;
   - `watcher_log.jsonl` names them all;
   - the restarted loop folds the log in and the run ends cleanly;
   - no provider lists anything afterwards.

Record the result in `research/19-multi-provider-fleet/l3-watcher.md`.

### Gate G3 (controller, live; user go-ahead and budget): evaluation (L4) and report

Run the modmult evaluation workload (`work=2^37`, `batch=65536`) as:
- an optimise run with `--providers vast,runpod,salad`;
- a Vast-only baseline;

both under the budget the user approves, through `scripts/fleet_eval.py`.

Report in `research/19-multi-provider-fleet/report.md`:
- rates per (provider, card);
- µ$ per Gmodmult billed: RunPod from `/v2/billing/pods`, Salad from the user's portal reading;
- interruptions and launch failures;
- the optimiser's split across providers;
- the watcher's record.

Re-measure the RunPod and Salad traits (dead prior, boot allowance, billing tail), and commit any
change with its evidence.
