# Fleet watcher droplet

A small droplet (`lab-fleet-watcher-<utc stamp>`, `s-1vcpu-1gb`, tag `lab-fleet-watcher`) runs
`lab fleet watch --once --providers vast,runpod,salad` every 60 s (systemd timer) and ends the
machines of any fleet run whose controller has been silent for more than 15 min.

    deploy/fleet-watcher/deploy.sh [--dry-run]

What it does: builds the wheel, uploads it to `fleet/_watcher/wheels/<name>` in R2, pre-signs a 1 h
GET, creates the droplet (cloud-init installs `laboratory[fleet]` into `/opt/lab-fleet-watcher`),
waits up to 10 min for `fleet/_watcher/heartbeat.json` newer than the deploy start with the wheel's
`lab_version` and a `watcher_id` equal to the new droplet's name (the env file carries
`LAB_FLEET_WATCHER_ID`; without it an old watcher of the same version would pass the check)
and whose `providers` are exactly the providers whose keys the deploy wrote into its environment
(the heartbeat names only the providers a pass listed whole, so a key that did not land or is
refused keeps the deploy from accepting a watcher that covers less), then deletes the older
`lab-fleet-watcher` droplets. If no such heartbeat appears nothing is deleted and the new droplet
is left (and billing) for you to inspect.

Keys, read where `lab` reads them (env, else the repo `.env`): R2 from `~/.cloudflare/r2.credentials`
plus `LAB_R2_ENDPOINT`/`LAB_R2_BUCKET` (required); `VAST_API_KEY` or
`~/.config/vastai/vast_api_key`; `RUNPOD_API_KEY` or `RUNPOD_API_KEY_FILE`; `SALAD_API_KEY` or
`SALAD_API_KEY_FILE`, with `SALAD_ORG` and `SALAD_PROJECT` (a Salad key without both is refused
before anything is built). A missing provider key just leaves that provider out of the watcher's
coverage. They land in `/etc/lab-fleet-watcher.env` (mode 600), sent
only as base64 inside the user-data. `--dry-run` makes no network call and prints the doctl command
and user-data with every secret masked.

Not covered: `poweroff` does nothing on DO, so this droplet has no on-box backstop; a stuck watcher
shows up as a stale heartbeat.
