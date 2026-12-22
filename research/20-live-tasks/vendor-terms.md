# Vendor terms check: non-monetary SHA-1 benchmark on Vast.ai, RunPod, SaladCloud

Read 2026-12-21 (desk research, no accounts). Not legal advice. Quotes are as returned by page
extraction/summarisation tools, so wording is verbatim only where in quotation marks; a few clauses
were paraphrased by the fetch tool (marked "paraphrase") and should be re-read on the page before
being cited externally.

Workload: 2048-bit modular multiplication, SHA-1 of the result, lookup against a table of keys.
No pool, no wallet, no ledger, no reward.

## Vast.ai
- URL: https://vast.ai/terms  (header: "Version Date: September 1, 2026"). No separate AUP; the
  footer lists Terms, Privacy, Compliance, Vulnerability Disclosure, Data Processing only.
- Crypto mining (Prohibited Activities, item 22): "If you purchase credits for use of services on or
  through the Website using a credit card, you may not engage in any cryptocurrency mining,
  including but not limited to Bitcoin mining, Ethereum mining, or any other form of digital
  currency mining. For the purposes of this agreement, "cryptocurrency mining" refers to the
  process of using computer processing power to validate and record transactions in a public ledger
  for a cryptocurrency network. This includes any operation that involves the use of Company or
  Provider resources to solve complex mathematical problems or algorithms associated with the
  generation or transaction of cryptocurrencies."
  - Payment-method-specific: yes, it applies only to credit bought by credit card. The secondary
    source was right about that.
  - The definition is tied to validating/recording transactions on a public ledger, or maths
    "associated with the generation or transaction of cryptocurrencies". A benchmark with no ledger
    and no coin is outside the literal definition.
- Proof-of-work / hashing: the words do not appear on the page.
- Benchmarking: the only "benchmark" text is item 7 / item 10(ii), about building an
  "index, benchmark, pricing-comparison service, market-data product" from site data. That is
  about benchmarking the marketplace's data, not benchmarking a rented GPU. Not applicable.
- Resale: item 10(iii) forbids redistributing/reselling feeds/datasets from the site (paraphrase of
  "to redistribute, resell, sublicense, publish or otherwise make available to any third party any
  feed, dataset"). Not about compute. Nothing resold in our case.
- Automated use: item 18 "Using any robot, spider, crawler, scraper, script, browser automation,
  web scraping, web harvesting" to access or extract Website data, "unless a separate written
  agreement allows it" (paraphrase of the tail); item 7 bulk/systematic/automated retrieval of site
  data to build databases/indexes; item 6 account creation by automated means; item 5 "undue
  burden on the Website". No API rate limits stated on this page. Caution: these are written about
  the Website; the official CLI/API is Vast's own product for renting, but the page does not
  expressly carve it out. Keep polling modest.
- Payments: all credit purchases final, refunds of unspent balance at Company discretion by payment
  method; chargebacks can suspend the account.
- Verdict: AMBIGUOUS-LEANING-ALLOWED on card credit. Not "plainly allowed" because "solve complex
  mathematical problems or algorithms associated with the generation ... of cryptocurrencies" is
  broad and a SHA-1 hash search against a key table is superficially what a miner does; a reviewer
  or automated abuse flag could read it that way. Literal definition (ledger/network) is not met.
  Making it unambiguous: (a) fund the account by a method other than credit card if possible (the
  clause does not reach it as written); and/or (b) ask support in writing and keep the reply.

## RunPod
- URL: https://www.runpod.io/legal/terms-of-service (same text at https://www.runpod.io/terms).
  Page shows "Last Updated: March 24, 2026". The /legal/acceptable-use-policy URL returns 404; no
  separate AUP found in search. A separate "AI Agent Policy" (https://www.runpod.io/legal/ai-agents,
  last updated December 7, 2026) covers Runpod's MCP/plugin tooling only.
- Crypto mining / proof-of-work / hashing / benchmarking: no clause found (Crypto.com appears only
  as a payment provider). Confirmed by extraction of the page, but a full-text read by a human is
  advisable since the fetch tool only summarised Section 9.
- Payment-method restrictions: none beyond Stripe/Crypto.com processing and "we are not
  responsible if your card issuer declines to authorize payment for any reason."
- Resale: "Resell any credits purchased through the Service without the prior written consent of
  Runpod." and "License, sell, transfer or commercially exploit the Site." Also "The Site may not
  be used in connection with any commercial endeavors except those that are specifically endorsed
  or approved by us." (Section 9 lead-in; this commercial-use sentence is worth noting, though it
  is plainly aimed at the website, and the service is sold for commercial compute.)
- Automated use: Section 6(4) "access or use the Site or the Service through automated or
  non-human means, whether through a bot, script or otherwise"; Section 9 "Engage in any automated
  use of the system, such as using scripts to send comments or messages", "use, launch, develop, or
  distribute any automated system, including without limitation, any spider, robot", and
  "Interfere with, disrupt, or create an undue burden on the Site"; Section 12 "if you unduly stress
  system resources". Read literally, Section 6(4) conflicts with Runpod's own API, MCP server and
  Terraform provider, so it cannot sensibly be meant to bar documented API use; but it is the
  clause that would be cited against an aggressive script.
- Other: Section 6 "you will not use the Site for any illegal or unauthorized purpose".
- Verdict: PLAINLY ALLOWED as far as mining goes (silent; nothing forbids it, nothing to
  misread). Residual risk is automated-access wording and generic unauthorised-purpose language;
  use the official API/CLI, not screen automation.

## SaladCloud
- Customer terms: https://salad.com/terms/saladcloud/ ("Last Updated: September 29, 2026"; listed on
  https://salad.com/terms-and-conditions as "Terms of Service for SaladCloud"). The Chef terms
  (September 28, 2026) are for people who donate their PCs and do not bind us. No standalone
  acceptable-use or prohibited-workloads page: https://salad.com/acceptable-use-policy is a 404, and
  the terms page links only to a "Report abuse" page.
- Crypto mining / proof-of-work / hashing / benchmarking: no clause on any of them in the customer
  terms. Salad itself documents running miners on SaladCloud as a product
  (https://docs.salad.com/container-engine/reference/recipes/lolminer, "Why Run Miners on
  SaladCloud", pool URL + wallet configuration; blog posts on Nockchain ZK proof-of-work mining on
  SaladCloud, https://blog.salad.com/nock-on-saladcloud). Chef-side mining is a documented
  fallback workload (https://support.salad.com/faq/jobs/mining-as-a-backup-workload). Even real
  mining is therefore plainly sanctioned by the vendor's own docs. The docs also describe
  "benchmark runs" and "parameter sweeps" as ordinary uses
  (https://cloud-support.salad.com/article/1019-f46a9a86ced43988).
- Prohibited workloads (Section 6): item 19 "deploy workloads that repeatedly fail, restart, or
  otherwise consume network resources without performing useful work"; item 11 "use the Site for
  any unlawful purpose or for the promotion of illegal activities"; Section 7 reserves the right
  "to suspend or stop any individual workload, container group, or other resource".
  Item 19 is the only clause worth a thought: a benchmark that produces results and is
  documented as research is performing useful work; a container crash-looping on interruptible
  nodes is the real exposure, so make sure restarts are bounded.
- Resale: item 10 "sublicense, resell, rent, lease, transfer, assign, timeshare"; item 20
  "operate, or use the Services to operate, a marketplace or service that resells raw SaladCloud
  compute capacity"; item 21 resale of the internet connection/IP. We resell nothing.
- Payment: "You represent and warrant that such information is true and that you are authorized to
  use the payment method." No card-specific mining rule.
- Automated use: item 15 "make any automated use of the Site, other than through the API in
  accordance with its documentation"; and no "unreasonable or disproportionately large load on our
  servers or network infrastructure". API use is expressly permitted; no numeric rate limits.
- Verdict: PLAINLY ALLOWED. Stay within the API as documented; ~50 nodes is normal usage.

## Cross-cutting notes
- The "no mining on card credit" claim is real, but it is Vast-only, applies to card-funded credit,
  and is defined by public-ledger validation or maths "associated with the generation or
  transaction of cryptocurrencies". RunPod and Salad have no such clause.
- Practical risk is not the contract text but automated abuse detection (sustained 100% GPU +
  hash-heavy kernels + a lookup table can look like a miner) and the label "proof of work" in
  names. Our own naming ("powchain", "PoW chain") could be read as mining by a human reviewer.
  Avoid wallet/pool/stratum terms in image names, process names and logs on rented machines, and
  describe the job as "integer/modular-arithmetic throughput benchmark".
- Limits of this research: pages were read via extraction tools, which sometimes summarise; no
  archived copies were taken; terms change (Vast and Salad both revised in Sept 2026).
  Snapshot the pages (PDF/print or Wayback) before the run so there is a dated record.

## What would make each unambiguous
- Vast.ai: email support (and keep the reply): "We run a non-monetary integer benchmark: 2048-bit
  modular multiplication, then SHA-1, then comparison to a key table. No pool, wallet, or
  cryptocurrency is involved. Is this permitted on card-funded credit, at ~50 instances for a few
  hours?" Alternatively fund via non-card method.
- RunPod: no action needed for mining wording; optional one-line heads-up to support about ~50
  pods via API.
- SaladCloud: no action needed; optionally tell support/account manager about ~50 container
  instances for capacity reasons (their network is interruptible, so concurrency may be limited
  anyway).


## User update (2026-12-21 ~18:55 UTC)

The user emailed Vast support about this workload and reports it is fully approved. Vast is used without the scale limit from here on.
