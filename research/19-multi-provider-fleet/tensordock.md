# TensorDock API research (checked 2026-12-20 10:10 UTC)

## HEADLINE: THE TENSORDOCK API IS SHUT DOWN. NOT INTEGRABLE.
VERIFIED (live unauthenticated GET, 2026-12-20):
- https://dashboard.tensordock.com/api/v2/locations, /api/v2/hostnodes, /api/v2/instances, /api/openapi.json
  all return HTTP 410: {"error":"gone","message":"The TensorDock API has been shut down. TensorDock is now Lightning AI.","url":"https://lightning.ai"}
- https://marketplace.tensordock.com/api/v0/client/deploy/hostnodes (legacy v0 marketplace API) returns 200 HTML
  "TensorDock is now Lightning AI"; marketplace.tensordock.com/* and tensordock.com redirect to https://www.tensordock.com/lightning
  (source comment on that page: "TensorDock sunset. Every page of this site redirects here").
- https://dashboard.tensordock.com/api/docs (and /instance-creation, /fetch-hostnodes etc.) now serve only a Lightning AI banner
  page ("TensorDock is now Lightning AI"); the v2 reference content is gone from the page. The Next.js shell returns the same
  27,787-byte page for every sub-path.
- docs.tensordock.com (GitBook) is still up but covers only dashboard/VM usage; it has NO API reference. Index: https://docs.tensordock.com/llms.txt
No successor TensorDock API exists; the redirect target is Lightning AI (https://lightning.ai), a different company/platform and API
(not researched: out of scope, and its docs were not read).
Caveat: a WebSearch summary claimed the v2 API was "current"; that came from stale third-party directories (apis.io, apievangelist)
and is contradicted by the live 410s. Trust the 410s. The api-evangelist/tensordock GitHub repo has only README/.gitignore (no spec).

## Which API generation is which
- Legacy marketplace API v0: https://marketplace.tensordock.com/api/v0/... (api_key + api_token form params). INFERRED from memory; now dead (page redirect).
- v2: https://dashboard.tensordock.com/api/v2/ (locations, hostnodes, instances; start/stop/modify/delete). Endpoint NAMES seen only via
  search snippets of https://dashboard.tensordock.com/api/docs/fetch-hostnodes and /instance-creation (page bodies unreadable by me). Third-party
  claim of 100 req/min/org: https://apis.io/apis/tensordock/tensordock-instances-api/ (unverified, INFERRED).
- v2 is the last/current generation, and it is shut down. Neither works today.

## Answers to the 10 questions
1 Auth/base/rate/SDK: base was https://dashboard.tensordock.com/api/v2 (INFERRED; now 410). Auth format not verifiable (docs gone). Official SDK: none found;
  only third-party (tensordock/tensordock-rs 2023, pytensordock, etc. via GitHub search). Not usable.
2 Supply listing: v2 had GET /locations and GET /hostnodes (location UUID + min RAM filters), GET /hostnodes/{uuid} (INFERRED from search snippet). Field names, public-vs-auth: UNKNOWN. Now 410 even unauthenticated.
3 Create VM: POST /api/v2/instances with hostnode UUID + port (INFERRED). Cloud-init existed in dashboard: user script is appended to a default
  #cloud-config (user: user, ssh_pwauth, package_update) - VERIFIED https://docs.tensordock.com/virtual-machines/cloud-init.md . Whether API accepted it: UNKNOWN.
  VM images are Ubuntu with NVIDIA drivers; NVIDIA drivers autoupdate on first boot and can break (VERIFIED same page). Capacity error text: UNKNOWN.
4 List VMs/charge: UNKNOWN (API gone).
5 Delete vs stop: UNKNOWN officially. VERIFIED from spot docs https://docs.tensordock.com/virtual-machines/spot-instances.md that storage keeps billing
  at the host's rate while a VM is not running (example: "$0.01/hr when outbid"); stopped VMs likewise bill storage (INFERRED).
6 Billing granularity/min charge/boot time: UNKNOWN.
7 Self-termination: no instance-scoped credential or metadata service documented anywhere I could read. Scoped tokens: UNKNOWN. poweroff semantics: UNKNOWN
  (and VMs keep storage billing when stopped). Provider max-runtime timer: none documented. Design assumption must be: NO on-box kill is possible.
8 Reliability: hosts could reclaim spot/interruptible VMs when outbid (VERIFIED spot-instances.md; beta, bid is per VM, host min bid ~50% of on-demand).
  Core Compute hosts "demonstrated consistent reliability"; Distributed hosts less so (VERIFIED https://docs.tensordock.com/virtual-machines/introduction-to-core-compute-vms.md).
  Downtime compensation min $5, max 100% of prior month spend, quorum of 4 monitors (VERIFIED https://docs.tensordock.com/legal-information/downtime-compensation.md, dated June 2024). No numeric uptime score field known.
9 Prices: no current prices obtainable (API 410, marketplace redirects). Not available as of 2026-12-20.
10 Account gotchas: moot; the service is sunset and the brand redirects to Lightning AI.

## Sources
- https://dashboard.tensordock.com/api/v2/locations (410 JSON)
- https://www.tensordock.com/lightning
- https://docs.tensordock.com/llms.txt
- https://docs.tensordock.com/virtual-machines/{cloud-init,spot-instances,introduction-to-core-compute-vms}.md
- https://docs.tensordock.com/legal-information/downtime-compensation.md
- https://dashboard.tensordock.com/api/docs/{fetch-hostnodes,instance-creation} (search snippets only)
- https://apis.io/apis/tensordock/tensordock-instances-api/ (third party)

## Recommendation
Drop TensorDock as a provider. If a second provider is wanted, evaluate Lightning AI separately (new research task: auth, scoped tokens, delete API, pricing)
or other direct-rental marketplaces (RunPod, etc.). Everything above for TensorDock is moot as a build target.
