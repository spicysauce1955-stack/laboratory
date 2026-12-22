# Vendor research: raising limits and using Vast, RunPod and Salad better

Desk research, 2026-12-21. No accounts, no spend, no keys read, no code changes. Scope was changed
mid-task by the user: no new vendors, only our existing three. (A first pass at a new-vendor survey was
dropped; one lead from it is kept in section 6.)
Legend: **DOC** = read in the vendor's own docs (URL given). **REPO** = read in our code or earlier
research. **INFERRED** = my reasoning, not a vendor statement. **UNVERIFIED** = secondary source or not found.

## 1. Account and platform limits, and how to raise them

| Vendor | Limit | Default | How to raise | Source |
|---|---|---|---|---|
| Salad | Org-wide replica quota across all container groups (we see "50 left") | not published; the API's example shows 500 | Portal "Quotas" page, or ask support. Free, no deposit mentioned | DOC https://docs.salad.com/container-engine/reference/quotas , https://docs.salad.com/container-engine/how-to-guides/troubleshooting |
| Salad | Replicas per container group | 500 max | fixed | same quotas page |
| Salad | Number of container groups | no limit found in the docs | n/a | UNVERIFIED (searched, none found) |
| Salad | Reallocations / recreates / restarts per minute | 10 each in the API's sample reply (`GET /quotas`) | support (not documented) | DOC https://docs.salad.com/reference/saladcloud-api/organizations/get-quotas |
| Salad | API rate | 240 requests/min per key | on request | REPO research/19-multi-provider-fleet/salad.md (read from https://docs.salad.com/reference/api-usage.md) |
| RunPod | GPU concurrency (all pods + serverless) | **8 GPUs on the $0 tier** | Move to a paid **usage tier** in the console, no support ticket: $250/month = 16 GPUs, $750/month = 48 GPUs, Enterprise (from $5,000) custom. The payment comes back in full as monthly credit | DOC https://docs.runpod.io/accounts-billing/usage-tiers.md |
| RunPod | vCPU concurrency | 64 / 256 / 512 by tier | same | same |
| RunPod | Hourly spend limit | $80/h; $100/h on $250 tier; $200/h on $750 tier | tier, or contact support "with details about your use case" | DOC https://docs.runpod.io/accounts-billing/manage-accounts.md |
| RunPod | Accounts older than 2026-11-18 | limits were set to the 12-month peak at no charge (1.5x peak above 48 GPUs) | check Console > Billing > Usage Limits; that tab is the source of truth | DOC usage-tiers page |
| RunPod | Balance floor | pods stop at $0; **a pod without a network volume is terminated** | auto-pay / low-balance alerts | DOC https://docs.runpod.io/pods/pricing |
| Vast | Spend **rate** limit (not a count of instances) | "near zero" until email verified; then rises automatically over time | verify email; enterprise users email contact@vast.ai; crypto payers are also eligible for increases | DOC https://docs.vast.ai/documentation/reference/account-settings |
| Vast | Max instances | none documented | n/a | UNVERIFIED |
| Vast | API rate | per endpoint, per identity (token + user + IP): a minimum interval between calls, HTTP 429, **no Retry-After header**; sample thresholds 1.0 s and 2.0 s on listing calls | contact support with "the endpoint(s), your expected call rate, and your account details" | DOC https://docs.vast.ai/api-reference/rate-limits-and-errors.md |
| Vast | Minimum deposit | $5; at zero balance running instances stop | autobilling | DOC https://docs.vast.ai/quickstart |

What to ask for:
- **Salad:** raise the replica quota well above the 50 left (the 2026-12 plan wants 12-100 cards; at one group
  per machine every machine is one replica). Say it is for batch-priority GPU jobs and give the peak you will
  hold. Check the Quotas page first; the number you see is quota minus used.
- **RunPod:** the $0 tier caps us at **8 GPUs**; a 12-card run cannot reach RunPod beyond 8 (our code reads
  the resulting 409 as "the account's GPU cap", providers/runpod.py:41,523). The $250 tier (16 GPUs) costs
  nothing extra if $250 is spent in the month, so it is free headroom for a $100 phase-2 budget only if the
  budget is topped up to $250; otherwise it is a $250 prepayment credited back. Decide with the user.
- **Vast:** make sure the email is verified, and (only if a 429 storm or a spend-rate refusal appears) write to
  support with endpoint names and call rates. Do not ask pre-emptively.

## 2. Supply: reaching more RTX 5080/4090/4080/5090

**Salad** (DOC, https://docs.salad.com/container-engine/explanation/infrastructure-platform/availability and
https://docs.salad.com/container-engine/explanation/billing-pricing/priority-pricing)
- Priority is the main lever: "higher priority levels get nodes first"; Lowest (`batch`) is cheapest and is
  preempted by higher-priority work. Priority can be raised on a running group at any time with no restart;
  lowering needs 1 h at the current level. Prices: RTX 4090 $0.160 (batch) / $0.253 (low) / $0.347 / $0.440;
  RTX 5080 $0.150 / $0.207 / $0.263 / $0.320; RTX 4080 $0.110 / $0.163 / $0.217 / $0.270 (https://www.salad.com/pricing).
- Availability is an estimate, not a reservation; choosing **more than one GPU class** "makes it easier to
  find nodes"; a stuck-allocating group should "add more GPU classes, raise the priority, remove country
  restrictions" (https://docs.salad.com/container-engine/how-to-guides/troubleshooting). Docs recommend
  5-10 % extra instances because run-to-request is never 100 %
  (https://docs.salad.com/container-engine/explanation/core-concepts/service-performance).
- Country restriction is `country_codes` on the group; omitted = anywhere. Our create body omits it (REPO
  providers/salad.py:676-690), which is already the widest setting.
- **Ours:** one container group per machine with exactly one GPU class (salad.py:680-690), so Salad's own
  "first available class" fallback is unused, and an offer list is capped by `MAX_OFFERS_PER_CLASS = 4`
  (salad.py:90, used at :609). With 50 quota and ~10 classes the cap is not what binds today, but at 4 per class
  a single popular class (RTX 5080) can never exceed 4 machines per search however much Salad reports.
  Searches repeat, so the fleet still grows; raising the constant only speeds the first fill.

**RunPod**
- Already searched both `SECURE` and `COMMUNITY` (runpod.py:85, 376). Stock is a 4-level bucket and we turn it
  into 1/2/4 copies (runpod.py:80). REST v2 has **no interruptible/bid field** (REPO research/19-multi-provider-fleet/runpod.md
  section 8, quoting https://docs.runpod.io/api-reference-v2/migrate-from-v1.md). So no cheaper tier to reach.
- Community Cloud is reported to be closed to new hosts, so its supply will only shrink (UNVERIFIED; one
  secondary source, https://oneaiapikey.com/resources/blog/qwen4-35b-a3b-runpod-cost).
- Create accepts `dataCenterIds` (a list, with `dataCenterPriority: availability`) and `allowedCudaVersions`
  (https://docs.runpod.io/api-reference/pods/POST/pods). The catalog read already returns per-data-center stock
  (REPO runpod.md line 19), so a create can name the data centers that are not NONE instead of any.
  INFERRED: that raises the chance a create does not 400 "out of stock".
- The hard supply ceiling for us is the **GPU concurrency of 8** (section 1), not stock.

**Vast** (our filters: `num_gpus=1`, `reliability>=0.95`, `rentable`, `rented=false`, `disk_space`, inet up/down
cost `<= $0.02/GB`, optional `cuda_vers`; vast.py:316-330)
- Vast says **unverified machines are filtered out of results by default**; `verified=False` widens the pool
  (DOC https://docs.vast.ai/search , https://docs.vast.ai/cli/reference/search-offers.md). Whether the SDK's
  `search_offers` adds that default itself for a raw query string: UNVERIFIED, test with one read-only search
  with and without `verified=False`.
- No measured figure exists for which filter costs the most offers. REPO evidence: only 2-5 RTX 4080 offers
  visible at a time in run 1, 7 passed in the Vast fleet eval, capped it at 10 live
  (research/18-vast-fleet/report.md:463, research/20-live-tasks/run1-run5-midrun.md:44).
  INFERRED ranking by likely cost: GPU-model list (RTX 5080/5090 are young), `reliability>=0.95`, `verified`
  (default), bandwidth caps, `cuda_vers`. **Cheap to measure, free to run**: one script that issues the search
  repeatedly, dropping one filter each time, and prints offer counts per model. That is read-only
  (`search_offers`), no rental.
- `cuda_vers>=12.8` is a correctness filter for Blackwell cards (5080/5090), not a supply choice. It is only
  sent when `min_cuda` is given (vast.py:327).
- The bandwidth cap (`$0.02/GB`) exists because bandwidth is billed outside `dph_total` (vast.py:59-61, ruling R21b).
  Keep it.
- Interruptible rental (below, section 4) is a second price tier on the same supply.

## 3. Boot time

Measured (REPO research/20-live-tasks/run1-run5-midrun.md:44-47): Vast rent-to-ready 60-210 s typical; in run 5
**4 of 12 hosts took 584-764 s and one never became ready in 1,214 s** (billed, destroyed). Salad: container
running 15 s after create (spend.md:21), first try later; the Salad boot also does `apt-get install python3` when
the image has none (boot.py:41-65). The per-task worker does not rebuild its uv environment per task: it is built
once at boot (run1-run5-midrun.md:123).

Levers, in the order I would try them:
1. **Bake the environment into the image** (python3, curl, uv, cupy, our worker). INFERRED for all three, with
   vendor support on the billing side: Salad bills only from the "running" state, never while allocating or
   downloading ("you will never pay for cold boot time",
   https://docs.salad.com/container-engine/explanation/billing-pricing/billing), so a pull is free and an
   in-container `apt-get`/`pip` is paid. Vast also says "you're not charged during loading" for the image pull
   (https://docs.vast.ai/instances/templates), but our dead launch m02 billed ~$0.075 (spend.md / midrun:158), so
   confirm on a real launch what "loading" excludes. Today we run `nvidia/cuda:12.8.1-base-ubuntu24.04`, which has
   no curl/wget/python3 (boot.py:41-47).
2. **Vast: build on a pre-cached base.** Vast base images (`vastai/base-image`, `vastai/pytorch`) "start faster due
   to caching" and are "pre-cached on many machines"; for large images Vast's own migration guide says "build on
   top of a pre-cached base" (https://docs.vast.ai/instances/templates ,
   https://docs.vast.ai/examples/migrations/salad-to-vast , https://docs.vast.ai/guides/templates/introduction).
   Vast quotes first launch at "5-60 minutes depending on image size", and 2-5 min to "running" before pull time
   (https://docs.vast.ai/examples/ai-ml-frameworks/axolotl-fine-tuning.md).
3. **Vast: filter on download speed.** Vast's docs filter large images with `inet_down >= 5000` Mbps. We filter
   only on bandwidth *price* (vast.py:323-325). Our `Offer` does not even record the speed (vast.py:119-139
   has `inet_down_cost`, no `inet_down`). Record `inet_down`, `disk_bw` and `dlperf` per offer and join them to
   the 584-764 s hosts of run 5 before choosing a floor. Do not guess a floor: it removes supply.
4. **Salad:** images are pulled once into Salad's caches in Europe and the US and then sent to nodes; smaller
   images and EU/US regions start faster; limit 35 GB compressed
   (https://docs.salad.com/container-engine/explanation/core-concepts/service-performance). The container object
   carries an `image_caching` flag in the API reply
   (https://docs.salad.com/reference/saladcloud-api/container-groups/get-container-group); Salad's own recipes set it
   to enabled (https://docs.salad.com/container-engine/reference/recipes/sogni-fast-worker). Our create body does
   not send it (salad.py:676-690). Its default is UNVERIFIED: set it explicitly and compare on a live group.
   Salad also keeps nodes with a workload for a while "to prevent repeated image pulls"
   (https://docs.salad.com/container-engine/explanation/infrastructure-platform/availability).
5. **Salad: reject slow nodes from inside.** IMDS `POST /v1/reallocate` lets a replica ask for a different node;
   Salad documents a bandwidth-check pattern for it and warns that over-using it excludes nodes from your pool
   (https://docs.salad.com/container-engine/how-to-guides/imds/imds-reallocate ,
   https://docs.salad.com/container-engine/tutorials/performance/network-bandwidth-checks). The worker could
   use it when its boot fetch is slow. Not used today.
6. **RunPod:** an image is pulled if not cached on that host; FlashBoot caching is a **serverless** feature, not pods
   (https://docs.runpod.io/serverless/workers/deploy , https://www.runpod.io/blog/serverless-gpu-cold-starts-flashboot).
   For pods the levers are a small/baked image and a registry close to the data center. Network volumes
   save weight downloads, not image pulls; our worker has no big weights, so skip them. Whether a pod bills during
   the pull: UNVERIFIED.
7. **Over-rent to absorb late boots** (plan D.2). Salad's own guidance is 5-10 %
   (service-performance page above). Run 5's 4-of-12 late hosts say Vast needs more, or a boot allowance far
   under 1,200 s with an early replacement (the loop already lets a dead launch be replaced; midrun:170 says the
   1,200 s allowance held the replacement for 20 minutes).

## 4. API usage improvements

- **Batch creates:** none documented for Vast or RunPod in what I read (Vast create is `PUT /api/v0/asks/{offer_id}`,
  one offer per call, https://docs.vast.ai/api-reference/creating-instances-with-api). Salad's batch is
  `replicas: N` on one group (up to 500), but we chose one group per machine because Salad has no
  delete-one-replica call (salad.py docstring lines 17-19). Keep that. Vast advises "batch requests where
  supported, reduce polling, spread traffic" (rate-limits page).
- **Spacing:** Vast uses one 2.0 s spacing for every call (vast.py:68-77); Vast's limits are per endpoint with
  different thresholds (the docs' samples show 1.0 s and 2.0 s), so INFERRED: listing could go faster than create.
  Salad's spacing is 0.25 s = exactly 240 requests/min, the documented limit, with no margin (salad.py:113-122,
  limit from salad.md section 1). Widen it to about 0.3 s, or the 429s are our own doing.
  Vast has no `Retry-After`; keep our own backoff.
- **Listing:** Vast v1 listing pages at 25 rows (vast.py:57), the API's own maximum per our code; a 100-machine
  fleet is 4 pages, fine. For one instance use the single-instance read rather than the full listing (its
  documented threshold was 2.0 s in the sample).
- **Events:** Vast now has notification **webhooks** (signed `X-Vast-Signature-256`, at-least-once, dedupe on
  `event_id`) for instance lifecycle, outbid and low-credit events, set up in Settings or via API
  (https://vast.ai/article/august-2026-product-update , https://docs.vast.ai/guides/reference/notification-webhooks).
  It needs an HTTPS endpoint we run, which the laptop loop does not have; worth it only for the always-on
  scheduler host. Salad and RunPod: no pod/instance webhooks found for these products (UNVERIFIED).
- **Interruptible / spot:**
  - Vast: `price` on create is a **bid** for an interruptible instance (min 0.001, max 128 $/h); outbid ->
    "your instance is stopped (killing running processes)"; data is kept and it resumes when priority
    returns, so **a stopped instance still bills storage** and must be destroyed by us
    (https://docs.vast.ai/api-reference/openapi/yaml/create_instance.yaml ,
    https://docs.vast.ai/guides/reference/faq/rental-types). Docs say 50-80 % cheaper (marketing range, not
    measured). `cancel_unavail` defaults to false for interruptibles (we send true for on-demand, vast.py:425).
    Our tasks are short and re-assignable (the worker loses at most its task), so this is the most promising
    price lever; the work is in the offer search (bid pool), the reconcile of `exited` instances and a preemption
    event in the decision core.
  - Salad: `batch` priority is the preemptible tier and we already use priorities. RunPod v2: none (above).
  - Preemption warning: Salad "instances will be interrupted with no warning"
    (https://docs.salad.com/container-engine/explanation/core-concepts/faqs); Vast gives none documented.

## 5. Concrete places in our code

| Where | What | Change worth making |
|---|---|---|
| src/lab/fleet/providers/salad.py:90 `MAX_OFFERS_PER_CLASS = 4` | cap of machines per class per search | raise (for example 8-12) once the quota is raised; the quota and `available_gpu_<priority>` still bound it (:609) |
| salad.py:676-690 create body | no `image_caching`, one class per group | send `image_caching: true` and A/B it on boot; optional later: several classes of one tier per group, but the group then hides which card each replica got (module docstring), so the worker would have to report its card |
| salad.py:113-122 `min_interval_s=0.25` | spacing equals the 240/min limit | 0.30 s |
| salad.py:120 `boot_allowance_s=2700` and boot.py:41-65 | apt-get python3 at boot, billed | bake python3/curl/uv/cupy into our own image |
| src/lab/fleet/providers/runpod.py:41,523 | 409 = GPU cap | read the cap from the account (Billing > Usage Limits is console-only; find whether the API exposes it: UNVERIFIED) or take it from a config so `max_machines` does not exceed 8 on the $0 tier |
| runpod.py:341-410 search | one read per cloud | pass the data centers with stock to the create (`dataCenterIds`) |
| src/lab/fleet/vast.py:316-330 query | filters | add `inet_down`/`disk_bw`/`dlperf` to `Offer` and the log first; then measure supply per filter (read-only) |
| vast.py:68-77 `min_interval_s=2.0` | one spacing for all endpoints | per-endpoint spacing, with listing faster |
| vast.py:416-430 create | on-demand only, `env={}` | optional `price=` bid path for interruptible; `template_id` is also accepted (request fields override the template) |
| model.py:80 `max_machines: int = 20` | fleet ceiling | not the binding limit: Salad quota (50 left) and RunPod GPUs (8) come first |

## 6. Leftovers and unverified items

- Vast per-endpoint rate thresholds: only samples seen (1.0, 2.0); the full table was not in the page text I got.
- Salad `image_caching` default, group-count limit, and who to ask for a quota above the portal's allowance: not found.
- RunPod: whether pods bill during an image pull; whether the usage limits are readable through the API.
- Not checked: any vendor's terms on hash/proof-of-work searches. Vast's terms are reported to forbid crypto mining
  on card-funded credits (https://gpupicks.com/vast-ai-review, secondary). Our workload is a hash search for a
  PoW chain, which a reviewer could read as mining. Worth reading the actual Vast, RunPod and Salad terms
  before a large run (not done here).
- One lead from the dropped survey, for later if supply stays short: **Shadeform** and **GPU.ai** both put a
  server-side lifetime on a rented machine (`auto_delete` by date or spend; `auto_terminate_hours`), which none
  of our three offers on every provider (https://docs.shadeform.ai/api-reference/instances/instances-create ,
  https://gpu.ai/docs/guides/gpu-instances). Not researched further.
