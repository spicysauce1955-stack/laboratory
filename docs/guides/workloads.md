# Workloads: a growing set of work items on OpenShift

A **workload** is one ID for a long computation that keeps growing. You create it once, then add
work to it whenever you like: new groups, or new parameter values for groups you already have.
The lab runs the work on the cluster under one limit, keeps track of every piece, and tells you
at any moment what is done, what is left and what failed. Every result says exactly which inputs
made it.

Use a workload when the work is **many small, independent pieces that keep arriving**. For a fixed
grid of runs, `lab sweep` is simpler. For one long job, `lab submit`.

Workloads run only on the OpenShift backend. Read the [OpenShift guide](openshift-backend.md)
first: setup, windows and GPU caps all apply here too.

```bash
# Once: create it. It needs the command your worker runs and how many may run at once.
uv run lab workload create -c "uv run python worker.py" --max-workers 4 --accelerators L4:1

# Any time: add work, from a file (format below). Safe to send twice.
uv run lab workload append w-20261207-141500-3fa2c1 --file batch-0042.json

# Watch it, and wait for it.
uv run lab workload status w-20261207-141500-3fa2c1
uv run lab workload wait   w-20261207-141500-3fa2c1 --until caught-up --timeout 6h

# When no more work will come: close it, wait for the end, take the results.
uv run lab workload seal    w-20261207-141500-3fa2c1
uv run lab workload wait    w-20261207-141500-3fa2c1 --until finished
uv run lab workload results w-20261207-141500-3fa2c1 --to results/
```

Every command prints JSON on stdout (messages go to stderr), so scripts can read it. The same
commands exist as MCP tools for agents: `workload_create`, `workload_append`, `workload_status`,
`workload_items`, `workload_manifest`, `workload_results`, `workload_pause`, `workload_resume`,
`workload_cancel`, `workload_retry`, `workload_seal`, `workload_list` and `workload_wait`.

## The words used here

| Word | What it means |
|---|---|
| **workload** | One ID (`w-YYYYMMDD-HHMMSS-xxxxxx`), one fixed copy of your code, one command, one size of worker, one limit, and a growing list of items. |
| **group** | A name you choose for a set of related work, for example one dataset. Each group has a **group folder** on the cluster's shared volume. Your jobs read and write it; the lab never looks inside. |
| **parameter set** | A name you choose (`p1`) for a set of values (`{"k": 2}`). Once sent, it never changes. |
| **item** | One piece of work: one group with one parameter set. Its key is `<group>/<param>`, for example `g00017/p2`. This is what is tracked, retried and returned. |
| **attempt** | One try at an item. An item may take several. At most one attempt's result is accepted. |
| **worker** | A job on the cluster that runs your command. It asks the lab for an item, works on it, hands back the result, and asks for the next. |
| **lease** | A worker's hold on the item it is working on. The worker renews it every 20 seconds while it works. If the lab hears nothing for 300 seconds (5 minutes), the lease runs out and the item can go to another worker (once the old worker's job is gone). If the worker's job is gone, its lease runs out at once. |

## 1. Write the worker

Your command runs inside each worker. It loops over the items the lab hands it, using the
`lab.workload` module:

```python
from lab.workload import items

for item in items():                       # one item at a time
    with item:                             # an error fails this item; the loop goes on
        data = open_group(item.group_dir)  # the group folder, in your own format
        state = load(item.checkpoint_path) if item.has_checkpoint else None
        for step in work(data, item.params, state):
            if item.stop_requested():      # window closing, pause or cancel
                save(step.state, item.checkpoint_dir)
                item.save_checkpoint()
                item.release()             # back in the queue; no attempt used
                break
        else:
            write_result(item.output_dir / "result.csv")
            item.complete()                # the result is saved, then handed in
```

What you get on each item:

- `item.key`, `item.group`, `item.param_id`, and `item.params` (the parameter values).
- `item.output_dir`: write the result files here, in subfolders if you like. A result holds
  **at most 10,000 files, and the list of their names must fit in 4 MiB**. `complete()` refuses a
  bigger one before anything is saved. Pack bulky outputs into one file, or write them to the
  group folder.
- `item.complete()`: makes everything in `output_dir` the result, all at once, then tells the
  lab. The commit writes `result.json` beside your files (each file's name, size and SHA-256).
  The lab checks every file against it before it accepts the result, and keeps only the
  SHA-256 of `result.json` itself, never the file list. A half-written result is never
  accepted. A result of up to 256 MiB is checked before `complete()` returns. A bigger one is
  checked by the controller in the background, one result at a time and as fast as the volume
  reads it, while the worker moves on; it is accepted at the controller's first tick (every 30
  seconds) after its check ends. A result still being checked is never failed for taking long;
  one whose check has not ended an hour after `complete()` fails with that reason. The hour
  includes time spent waiting its turn behind other big results, so very many of them on a slow
  volume can reach it before their own check starts. Once the
  result is handed in, the item takes no more checkpoints.
  (`item.commit()` and `item.ack()` are the two halves, if you need them apart.)
- `item.group_dir`, `item.checkpoint_dir`, `item.checkpoint_path`, `item.has_checkpoint`: see
  the next two sections.

What happens when things go wrong inside the loop:

- **An exception** in the `with item:` block fails that attempt with the error message, and the
  loop moves on to the next item. The item is tried again, up to `--max-attempts` (default 3).
  After that it is `failed`, with the reason of every attempt kept.
- **Ending the block without `complete()` or `release()`** fails the item too.
- **A worker that loses contact with the lab** keeps retrying for five minutes (one lease
  period), then stops itself (exit code 70). This makes sure no two jobs of one group ever run
  at once. A worker whose `complete()`, `release()` or `fail()` got no answer takes no new
  item: the loop ends (`WorkloadUnavailable`), and the lab decides that item when its lease
  runs out (a saved result is still accepted).

The loop ends by itself when the workload is paused, cancelled or finished, when the window is
about to close, or after 5 minutes with nothing to do (`LAB_WORKLOAD_IDLE_S` changes that). The
worker then exits; the lab starts new workers when there is work again.

New parameter values you append later reach the running workers as ordinary items. You never
restart anything.

## 2. Checkpoints, per item

An item can run longer than a window. To carry it across, save a checkpoint when asked to stop:

1. Write your state into `item.checkpoint_dir`.
2. Call `item.save_checkpoint()`. It replaces the previous checkpoint in one step, so a crash
   never leaves a torn one.
3. Call `item.release()`. The item goes back to the queue and no attempt is used.

The next attempt starts with `item.has_checkpoint` true and reads `item.checkpoint_path`. Never
write into `checkpoint_path` directly. On a network volume a checkpoint saved by another pod may
show up a moment late: the SDK waits up to a minute for one the lab has recorded, then says so
on stderr and starts the item from the beginning.

Two rules protect your GPU time:

- **An item released at two window closes without ever saving a checkpoint fails** with
  `cannot resume: no checkpoint after 2 windows`. It would never finish. A release for a pause or
  a cancel does not count.
- **An item with no checkpoint is not started when too little of the window is left** (less than
  the schedule's minimum slice). An item with a checkpoint may still resume.

**Once an item's result is accepted, the lab deletes its checkpoint** (the current one, the
previous one and any unfinished save), within a few ticks. Keep nothing you need in
`checkpoint_dir`: what you want to keep goes in the result, or in the group folder.

## 3. The group folder, and what the lab does not undo

`item.group_dir` is the group's folder on the shared volume. Every item of the group sees the
same folder. Use it for data the group's items share, in whatever format you like.

> **What the lab does not undo: a job's writes to its group folder.**
>
> When an attempt fails, or its worker dies, whatever it wrote into the group folder stays there.
> The next job of that group (a retry, or another parameter set) sees it. The lab only
> guarantees that **no two jobs of one group run at the same time**.
>
> So make your group writes safe to repeat: write to a temporary name and rename it, or check
> what is already there before you add to it. Or keep the item's changes in its checkpoint until
> `complete()`, and only then write them to the group folder.

**One job per group at a time.** A group is busy while one of its items runs. If a worker loses
contact, its group stays busy until the lab is sure that worker job is gone. Only then may another
job of the group start. A workload with one big group therefore runs one item at a time, however
high `--max-workers` is.

**One at a time is not "everything visible at once".** On a network volume there is no barrier
between one job of a group and the next: the next may start seconds after the previous one ended,
on another node, before that node shows the previous job's last writes. So in the group folder:

- open files by name; when one you expect is missing, look again a little later before you
  decide it was never written;
- never decide something is absent because a directory listing does not show it;
- make the last step of a write a rename (as above), so a reader sees a whole file or none.

## 4. Create a workload

```bash
uv run lab workload create -c "uv run python worker.py" --max-workers 4 \
    [--accelerators L4:1] [--cpus 4 --memory 16] [--max-attempts 3] \
    [--mount data-pvc:/data:ro] [--secret-env MY_SECRET] \
    [--name my-run] [--request-id create-2026-12-07] [--no-dirty]
```

- `--max-workers` is how many items run at once. It is a ceiling: one new item gets one worker,
  not four.
- `--accelerators`, `--cpus`, `--memory`, `--mount` and `--secret-env` work as for
  `lab submit --backend openshift`. Every worker gets the same size.
- Your code is fixed at create time, exactly as for a submit: a dirty tree is snapshotted (or
  refused with `--no-dirty`). To change the code, create a new workload.
- `--request-id` makes a create you have to resend return the same workload instead of a second
  one.
- `create` runs the usual checks first (`lab doctor --cloud openshift`): the controller answers,
  the quota can hold one worker, a GPU model has a cap. `--no-preflight` skips them.

The ID is all you need later. `create` also writes a small pointer under `runs/workloads/`, but
`lab workload status <id>` works from any machine logged in to the cluster (set
`LAB_OCP_CONTEXT`).

## 5. Add work (append)

An append is one JSON file:

```json
{
  "request_id": "2026-12-07-batch-0042",
  "params": [{"id": "p2", "values": {"scale": 2}}],
  "items":  [{"group": "g00017", "params": ["p2"]},
             {"group": "g01999", "params": ["p1", "p2"]}]
}
```

- `params` declares parameter sets. Sending one again with the same values is fine. Different
  values under a known name are refused, and nothing in that append is applied.
- `items` pairs each group with the parameter sets to run on it. A new group is created by its
  first item. Nothing is expanded for you.
- An item that already exists is not added twice. The answer lists it under `already_present`.
- Names are 1 to 128 letters, digits and `._:@+-`, starting with a letter or digit.

**The request ID makes an append safe to repeat.** If the answer gets lost, send the same file
again: you get the same receipt back, marked `"replayed": true`, and nothing is added twice. The
same ID with different content is refused (409). Several people or scripts may append at the
same time; nothing is lost and nothing is doubled.

The receipt says what the append did: `items_added`, `items_already_present`, the new groups and
parameter sets, and `items_cursor`. To list just the items an append added, page from that
cursor, and **skip it when `items_added` is 0** (a page of zero items is refused):

```bash
r=$(uv run lab workload append "$WID" --file batch-0042.json)
added=$(echo "$r" | jq .items_added)
if [ "$added" -gt 0 ]; then
  cursor=$(echo "$r" | jq -r .items_cursor)
  left=$added
  while [ "$left" -gt 0 ]; do              # a page holds at most 5,000 items
    n=$(( left < 5000 ? left : 5000 ))
    page=$(uv run lab workload items "$WID" --cursor "$cursor" --limit "$n")
    echo "$page" | jq -c '.items[]'
    left=$(( left - n ))
    cursor=$(echo "$page" | jq -r '.next_cursor // empty')
    [ -n "$cursor" ] || break
  done
fi
```

An append to a sealed or cancelled workload is refused.

## 6. Watch it

```bash
uv run lab workload status <id>
uv run lab workload items  <id> [--state failed] [--group g00017] [--limit 100] [--cursor C]
uv run lab workload wait   <id> --until caught-up|finished [--timeout 6h]
uv run lab workload list
```

`status` gives the item counts, the workers (`limit`, `running`, `starting`) and `progress`.
`items.running` can be above the worker limit for a moment: an item whose result is being
checked still counts as running, while its worker has already taken the next item.
In the counts, `accepted` is the number of items taken into the workload so far (every item
your appends added); it is not the number of accepted results, which is `succeeded`. The others
(`queued`, `running`, `succeeded`, `failed`, `cancelled`) say where those items are now.

| `progress` | Meaning |
|---|---|
| `working` | Something is queued or running. |
| `caught_up` | Nothing is queued or running, and you may still append. |
| `finished` | Sealed, and every item is done (succeeded, failed or cancelled). |
| `cancelled` | Cancelled. |
| `blocked` | Workers keep failing before they take their first item. See below. |

While items wait, `waiting_reason` says why:

| `waiting_reason` | Meaning |
|---|---|
| `paused` | You paused the workload. |
| `waiting_for_window`, `window_closed` | Outside a window. Workers start in the next one. |
| `gpu_cap` | The GPU cap for the model is in use (by other jobs, or by this workload's workers). |
| `over_cap` | A worker asks for more GPUs than the model's cap allows, so it can never start. Ask for a higher cap in the schedule, or make a new workload with fewer GPUs per worker. |
| `storage_full` | The shared volume does not have room for the worker's last checkpoint plus 1 GiB. No new worker starts, and running workers take no new item (the ones they hold run on) until there is room. Free space on the volume (your group folders, old results). |
| `worker_limit` | All `--max-workers` are busy. |
| `group_busy` | Every waiting item's group already has a job running. |
| `starting` | A worker job was made and its pod is starting. |
| a quota's message | The namespace quota has no room for another worker pod. |
| `blocked: ...` | See below. While a worker still runs an item, `progress` stays `working` and the reason ends with `(N workers still running)`. |

**Blocked.** When a workload's workers keep failing before their first item (two in a row), the
workload becomes `progress: blocked`. Its `waiting_reason` says why, for example
`blocked: can never start as specified: ...` (the cluster cannot run the pod as asked: a quota's
hard limit, a node label, a taint), or how the last worker ended (your code crashing on import,
say). While blocked, the lab does not keep making doomed workers: it tries one probe worker every
10 minutes. Fix the cause, then clear the block at once with `resume` (it works whether or not
the workload is paused) or a `retry` that puts failed items back; a worker that takes an item
clears it too. An `append` that adds items does **not** clear it (new items do not fix workers
that cannot start): it only makes the next probe start at once, one worker. A quota that
changes after `create` shows up here, as `blocked`, not as a refused append.

**`items`** lists items with their state, attempts, last reason and whether they have a
checkpoint, one page at a time (`next_cursor` continues; `null` means the end).

**`wait`** checks every 30 seconds (never faster) until the target:

- exit **0**: reached (`finished` also counts as caught up);
- exit **4**: the workload was cancelled instead, so `wait && publish` never publishes it;
- exit **1**: `--timeout` ran out (the last status is printed) or an error;
- exit **2**: bad arguments.

A controller restart, a network hiccup or an expired `oc login` during a wait is "no news yet":
the wait keeps going. Use `wait`, not a loop around `status`.

## 7. Pause, resume, cancel, retry

```bash
uv run lab workload pause  <id>
uv run lab workload resume <id>
uv run lab workload cancel <id>
uv run lab workload retry  <id> [--items g00017/p2 --items g01999/p1]
```

| Command | What happens | Results already accepted |
|---|---|---|
| `pause` | No new items are handed out. Running items are asked to stop: your code saves a checkpoint (or not) and releases them, and the workers exit. A worker holding no item is stopped at once, started or not. | kept |
| `resume` | Undoes a pause. Workers start again (in a window). It also clears `blocked`, so the lab tries a worker at once, whether or not the workload was paused. | kept |
| `cancel` | Every queued item becomes `cancelled`, and the workload accepts nothing more. Running items are stopped as for a pause. A result one of them still completes is accepted. | kept, and listed by `results` |
| `retry` | Failed items go back to the queue with a fresh set of attempts. Without `--items`, every failed item. Their attempt history is kept. Clears `blocked` when it puts any back. | untouched |
| `seal` | Closes the workload to new appends. When every item is done it is `finished`. | untouched |

Every command is **safe to repeat**. Pausing a paused workload does nothing and answers
`"already": true`. Retrying an item that is already queued again does nothing. So if an answer
gets lost, just run the command again. `retry` refuses (naming it) a key that does not exist, or
that is succeeded or cancelled.

## 8. Results and the manifest

```bash
uv run lab workload results  <id>                      # list them
uv run lab workload results  <id> --to results/        # also download them
uv run lab workload results  <id> --limit 500 [--cursor C]
uv run lab workload manifest <id>
```

`results` lists every accepted result: the item's key, group, `param_id`, `params`, the attempt
that was accepted, `result_sha256` (the SHA-256 of its `result.json`) and `files` (how many files
it holds). With `--to DIR` it also downloads each result to `DIR/<group>/<param_id>/`, along a
chain of checks:

1. `result.json` first, checked against `result_sha256` (the lab's own record). It is kept as
   `DIR/<group>/<param_id>/result.json`.
2. Then every file `result.json` lists, to `DIR/<group>/<param_id>/<name>`, each checked against
   its SHA-256 there.

- A file that does not match is not kept, and the command exits 1 naming it. A `result.json`
  that does not match `result_sha256` stops that result before any of its files is fetched.
- A file already in `DIR` with the right SHA-256 is skipped. So if a big download is cut off,
  run the same command again: it fetches only what is missing.
- A file already in `DIR` that differs is never overwritten. Move it away and run again.

Results download 8 at a time, because each request to the controller opens its own tunnel and
one at a time is slow. Set `LAB_OCP_FETCH_CONCURRENCY` (1 to 32) to change that number; `1`
downloads one result at a time.

`--limit` returns at most that many results; pass the printed `next_cursor` back as `--cursor`
for the next page (`null` means the end). The MCP tool returns 100 at a time.

**Results that arrive late still count.** If a worker loses contact and its lease runs out, the
item may run again on another worker. The first result that verifies is the one accepted. The
other attempt is recorded as `superseded` and is never returned. A result that was saved just
before its worker died is accepted when its lease runs out, and the item does not run again.
A network volume can show such a result up to a minute late, so an item whose lease ran out with
nothing accepted waits two minutes (the verification grace) before it runs again; a result that
shows up by then is still accepted, as the item's first attempt.

**The manifest** is the record for your paper: every item, its state, its parameter values (and
their digest), every attempt (worker, times, outcome, reason, whether it started from a
checkpoint), the accepted result (`result`: its attempt, `result_sha256` and file count), and the code
revision the workload ran. Once the workload is `finished`, `complete: true` means every item
succeeded; any `failed` or `cancelled` item makes it `false`. Failed items do not stop
`caught_up` or `finished`; judge completeness on the manifest. **One exception to "finished is
final":** an item that failed because its worker was lost on its last attempt can still turn
`succeeded` (and `complete` turn `true`) for up to two minutes after the workload reads
`finished` -- the verification grace above, in case the volume shows its result late. If
`complete` is `false` with such an item, read the manifest again two minutes later before
re-running anything.

## 9. Windows and GPU caps

Workers are ordinary OpenShift jobs to the lab, so everything in the
[OpenShift guide](openshift-backend.md#windows) applies:

- Workers run **only inside a window**. At the close your code is asked to stop (save a
  checkpoint and release), and the worker ends. New workers start in the next window.
- A GPU workload's workers count against the **per-model GPU cap**, oldest request first. A
  workload can take the whole cap if nothing older is waiting; workers end at every close, so
  jobs submitted meanwhile get their turn.
- A worker never resumes. When its time ends, that worker job is finished. The items carry the
  progress (through their checkpoints), not the workers.

## 10. How workers run

- **Each worker builds its own environment.** Every worker unpacks the code and builds its own
  venv in its own job folder; the uv cache on the volume is shared. On a network volume that
  takes a while (often a minute or more), but workers live long, so it is paid once per worker,
  not once per item. A worker that is starting shows as `starting`.
- **Worker credential.** Each workload has its own worker token. The controller derives it from
  a secret of its own and stores it on the volume at `workloads/<id>/worker.token`; workers read
  it from there. It lets a worker take and hand back items of its own workload, and nothing else.
  The controller's admin token never enters a job pod. Only this namespace's pods mount the
  volume.
- **Folders are made with default permissions.** Worker job folders are created like any other
  job's. Pods are assumed to run under the namespace's one user ID (OpenShift's `restricted-v2`).
- `log_metric` inside a worker writes to that worker's own `metrics.jsonl`. An item's output is
  its result files.

## 11. When something goes wrong

| What you see | What it means, and what to do |
|---|---|
| `progress: blocked`, `blocked: can never start as specified: ...` | The cluster cannot run a worker as asked: ask for the quota or the node it names (the size is fixed per workload; a smaller one needs a new workload). Then `lab workload resume <id>` to try again at once, or wait for the next probe (every 10 minutes). |
| `progress: blocked` with an error from your code | Workers crash before their first item, for example on import. Fix the code: that needs a **new** workload (the code is fixed per workload). Cancel this one; its accepted results stay. |
| Items `failed` | `lab workload items <id> --state failed` shows each one's `last_reason` and attempt history. Fix the cause (data, parameters), then `lab workload retry <id>`. |
| `cannot resume: no checkpoint after 2 windows` | The item is too long for one window and never saved a checkpoint. Add checkpoints (section 2), then retry it. |
| `waiting_reason: gpu_cap` for a long time | Other jobs hold the GPU cap. It frees up as they end or at the window close. |
| `waiting_reason: group_busy` with idle workers | Everything left belongs to groups already running. One job per group is a rule, not a fault. |
| An append or a pause refused because the controller is older | The controller must be at least as new as your lab, within the same major version. Run `lab openshift setup` to upgrade it (it serves the whole namespace). |
| `results --to` exits 1, a file (or `result.json`) "does not match its accepted sha256" | The download was damaged, or the file on the volume changed after it was accepted. Run it again; if it repeats, look at the file on the volume. |
| A lost answer to append, pause, retry... | Run the same command again. All of them are safe to repeat. |
| The controller restarted | Nothing is lost if it is back within 5 minutes: workers retry through the gap, and no item is taken from a worker for 5 minutes after the restart. A longer outage ends the workers (each stops itself after 5 minutes without contact); their items run again, from their last checkpoint, and a result saved before that is still accepted. |

## 12. Limits

- **After a controller restart, no lease expires for 300 seconds.** The controller could not hear
  workers while it was down, so it gives them a full lease period to check in again. A worker
  rides out a controller outage of up to 5 minutes; a longer one ends it (see section 11).
- **A worker heartbeats every 20 seconds; a lease runs out after 300 seconds of silence**, or at
  once when the worker's job is gone. Then the item can be given to another worker -- only once
  the old worker job is gone and, when nothing of the item was accepted, at least 120 seconds
  after the lease ran out (a result the volume shows late is still accepted).
- **One item per worker at a time.**
- **A result holds at most 10,000 files, and the list of their names must fit in 4 MiB.** Pack
  bulky outputs into one file, or write them to the group folder. The limit holds however the
  result arrives: a result over it, found when a lease runs out, is refused (the attempt is
  lost, with that reason), never accepted.
- **The code is fixed per workload.** Appends add data and parameters only.
- **Every worker has the same size.** There is no per-item CPU, memory or GPU request.
- **The append check is the version only.** `append` (like every command that changes a
  workload) checks that the controller's lab version is the same as yours or newer within the
  same major version; reading commands never check. The quota and schedule checks run at
  `create` only. A quota that changes later shows up as `blocked` in `status`, not as a refused
  append.
- **Each worker builds its own environment** (section 10). A shared one is a later improvement.
- The lab never reads your group folders or your result files. They are your format.
