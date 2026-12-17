# The on-box backstop now ends a Vast rental (Task B1)

Date: 2026-12-17. Branch `fix/vast-backstop`. Evidence for the bug: `spike.md` §1 (branch
`feat/fleet-spike`). Code: `SELF_DESTRUCT_CMD` in `src/lab/backends/skypilot.py`.

## What was wrong

Both of the box's own lifetime bounds end in `SELF_DESTRUCT_CMD`: the boot watchdog armed by
`build_setup_script` (boot allowance / `wall + margin + boot`) and the run script's
`wall + SELF_DESTRUCT_MARGIN_S` backstop. Until this fix that command was only a poweroff chain:

    sudo poweroff -f || poweroff -f || sudo shutdown -h now || shutdown -h now

The spike measured, in one configuration (a direct rental, runtype ssh, the nvidia/cuda devel
image, one host, one run), that every link exits 1 (`System has not been booted with systemd…` /
`Failed to reboot: Operation not permitted`; `CapEff` has no `CAP_SYS_BOOT`), and the instance
stayed `running` and billing. It has not been checked on a SkyPilot-launched box (see *What this
does not show*). So on Vast neither bound could be counted on to end a rental; what could was
the laptop's supervisor teardown, SkyPilot's autostop and `lab reconcile`. CLAUDE.md and the
`build_run_script` docstring table said the opposite ("Vast: `poweroff` ends the rental"),
which nothing had measured.

## The fix

`SELF_DESTRUCT_CMD` now asks Vast first and powers off second:

1. Find `CONTAINER_ID` and `CONTAINER_API_KEY`: from its own environment, else from PID 1's
   (`/proc/1/environ`, NUL-separated; `LAB_PID1_ENVIRON` overrides the path for tests). Vast puts
   them only in the onstart's and PID 1's environment. SkyPilot runs setup over ssh and the run
   script under a Ray worker, so the backstop usually has to read PID 1's copy.
2. If both are present: `DELETE https://console.vast.ai/api/v0/instances/$CONTAINER_ID/` with
   `Authorization: Bearer $CONTAINER_API_KEY` (the request the spike measured working: JSON
   content type, body `{}`). 200 or 404 (`no_such_instance`, already gone) end the loop.
   Anything else (5xx, `000` = no answer) is retried up to three tries, 10 s apart, 30 s cap each.
3. Then the unchanged poweroff chain. On Vast it is no longer relied on (where measured, it
   failed harmlessly). On GCP it is still what
   TERMINATEs the VM. A box without both variables (GCP, DO) goes straight here, silently, with
   the chain's own exit status.

Constraints the command keeps, each pinned by a test (`tests/test_skypilot_self_destruct.py`):
one line with no single quote (both callers embed it in `bash -c '...'`); no `set -x`, curl
silent, output discarded; the key never on a command line (`echo` is a bash builtin, and curl
reads the header as config on stdin with `-K -`, so `ps`/`/proc/<pid>/cmdline` never show it).
The tests run the real generated shell with recording fakes for `curl`, `sudo`, `poweroff`,
`shutdown` and `sleep` first on `PATH`, plus one test with the real curl against a loopback
server that checks method, path, Bearer header, content type and body.

**What this changes on a Vast box:** the run script's wall + margin backstop (armed at run start,
fires at `wall + 600 s` — 600 s after `timeout`'s TERM, about 570 s after its KILL at the end of
the 30 s grace) now really deletes the instance, which it never could before; so do the boot
watchdog's two deadlines.

## Live evidence

**Why the backstop was exercised directly.** In the natural order the backstop is the *third*
mechanism in line on a Vast job and is timed to fire only after the other two: the supervisor tears
down at the wall (`timeout` ends the entrypoint, the supervisor sees a terminal job), SkyPilot's
autostop downs an idle cluster 5 min after the job ends (`DEFAULT_AUTOSTOP_MIN`), and the run
script's backstop only fires at `wall + 600 s`; the boot watchdog is later still. A `--timeout 3m`
job would only have shown the supervisor winning. So the job's own command armed the generated
`SELF_DESTRUCT_CMD` — byte for byte from commit `e1545cc`, in the same detached form the run
script uses (`nohup setsid bash -c 'sleep 45; <SELF_DESTRUCT_CMD>' … &`) — 45 s after the
entrypoint started, then slept 600 s under an 8 min wall cap. Before arming, it printed only
variable *names*/counts (script: operator scratch, not committed).

Job **`20261217-152925-898b44`** (`--backend skypilot --cloud vast --accelerators RTX5060:1
--timeout 8m`; clean tree at `e1545cc`). Rental **66441525**, machine 9977, Texas, RTX 5060 Ti,
billed `dph_total` $0.2801/h ($0.185 GPU + $0.095 disk). Timeline (UTC; laptop clock unless
noted; the watcher polled read-only `show_instances` every ~16 s, filtered by the job id in the
label):

| time | event | source |
|---|---|---|
| 15:29:25 | `lab submit` | manifest `started_at` |
| 15:29:33.5 | rental starts | Vast contract `start_date` |
| 15:29:43 | first listed (`actual_status` null), `running` from 15:29:59 | watcher |
| 15:31:10 | entrypoint starts; box reports `uid=0`, **own env has neither `CONTAINER_ID` nor `CONTAINER_API_KEY`**, PID 1's environ has **2 of 2** names, `curl` at `/usr/bin/curl`; backstop armed (+45 s) | job log (box clock) |
| 15:31:52 | last listed, `running` | watcher |
| **15:31:55.3** | **rental deleted** — 45.3 s after arming, i.e. the backstop's own DELETE | Vast contract `deleted_at` |
| 15:32:08 | first absent (and on the next two polls) | watcher |
| 15:32:14.9 | supervisor: "cluster is gone, ending wait"; `sky.down` → `ClusterDoesNotExist`; vast-sdk direct fallback **destroyed `[]`** | job log |
| 15:32:35 | `state: failed` ("cluster disappeared mid-run"), **`teardown_status: succeeded`** | `lab status` |

**The backstop got there first.** The rental was gone 19.6 s before the supervisor noticed
anything, and the supervisor's teardown found nothing left to destroy (`vast_destroyed: []`).
The supervisor was alive throughout and its own wall-clock teardown was not due until ~15:39. No
rental carrying the job id remained afterwards (three consecutive empty polls). The four
`lab-break-hashes-*` rentals were counted on every poll before, during and after (4 of 4 each
time); only that count was recorded, and nothing of theirs was acted on.

The box run also confirmed the premise of reading `/proc/1/environ`: under SkyPilot the run
script's process (a Ray worker over ssh) does **not** inherit `CONTAINER_ID`/`CONTAINER_API_KEY`,
so a backstop that only looked at its own environment would have silently skipped the DELETE.

Two earlier submits rented nothing: `20261217-152811-81d5b3` (`RTX3090:1 --price-cap 0.6`) and
`20261217-152832-844230` (`RTX3090:1`) were refused by the SkyPilot API server's catalog (v0.14.3,
see *Notes for later tasks*), which no longer lists a 1x RTX 3090. Both ended with
`teardown_status: succeeded` and `vast-sdk fallback destroyed []`. RTX 5060 Ti was then the
cheapest 1x GPU with live offers (the cheapest live offer was $0.087/h; SkyPilot's pick billed
$0.280/h); V100, cheaper in the catalog, had no matching live offer.

## Cost

Vast's own charges API (`show_invoices_v1(charges=True)`, row `instance-66441525` only), read
three times after deletion:

| read (UTC) | GPU | disk | bandwidth | total |
|---|---|---|---|---|
| 15:32 (≈ 1 min after deletion) | 0.048 h × $0.185 | 0.048 h × $0.095 | $0 | $0.014 |
| 15:47 (≈ 16 min after; unchanged at 15:53) | 0.092 h × $0.185 = $0.017 | 0.092 h × $0.095 = $0.009 | $0 | **$0.026** |

A third read at 15:53:48 returned the same 0.092 h and $0.026, so the figure had settled.

**Spend: $0.026** (cap $1). The two refused submits rented nothing ($0). Billed 0.092 h = 331 s
against a rental that existed for 141.7 s (`start_date` → `deleted_at`): Vast kept billing
**~3.2 min past the deletion**, inside the 1.1–4.3 min tail the spike measured. That tail is
Vast's, not the backstop's — the rental was gone from every listing 13 s after the DELETE.

## What this does not show

- **`poweroff` on a SkyPilot-launched box.** The only poweroff measurement is the spike's single
  direct rental (runtype ssh, nvidia/cuda devel image, one host, one run). The live job here
  measured the DELETE, not poweroff: it read no `CapEff`, did not look at PID 1's init and never
  ran the chain on its own. So "poweroff fails on Vast" is established for that configuration
  only. The fix does not depend on the answer, because the DELETE runs first on any box that has
  both variables, and the docs now say only that `poweroff` is not relied on.
- **The timers themselves on a real box.** The live run fired the command from the job, in the
  run script's own detached form, not from the boot watchdog's or the run script's timer. Those
  timers are unchanged, and `TestItSurvivesBeingEmbedded` runs both generated scripts end to end
  locally with the real command at their end.
- **GCP and DO.** Unchanged by construction (neither variable exists there, so the command goes
  straight to the old chain), and pinned by `TestOffVastItIsThePoweroffChainUnchanged`; not
  re-run live.
- **When it matters.** On Vast the backstop now *can* end the rental, but it is still the last
  line: it acts only if the supervisor is gone and autostop did not down the box (a dead skylet, a
  hang before the run phase — the boot watchdog's case).

## Notes for later tasks

- **SkyPilot client/server skew right now:** the API server reports v0.14.3, this venv's client
  is 0.13.0 (`sky gpus list` warns). Submit and teardown worked here, but CLAUDE.md's skew rule
  applies: `reconcile --apply` refuses under skew. Not touched (rule: never restart/upgrade it).
- **SkyPilot puts the account's Vast API key on every box it rents** (`echo "<key>" >
  ~/.vast_api_key` in its onstart, `sky/provision/vast/utils.py`). That key can act on the whole
  account, unlike `CONTAINER_API_KEY`. Pre-existing; the direct-rental fleet does not inherit it.
  The fix adds no exposure: the per-instance key was already readable by any root process on the
  box via `/proc/1/environ`, and the command never writes it anywhere.
- **The lab's own record of this job is incomplete:** a job whose cluster disappears mid-run
  ends with `cost.actual_usd` and `duration_seconds` null, so `lab list`'s spend counts it as
  unknown; and `hourly_basis` reads "+ 0GiB disk $0.0000/hr" although Vast's `dph_total` ($0.2801)
  includes $0.095/h of disk. Both pre-existing, outside this task.
