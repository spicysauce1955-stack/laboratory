#!/usr/bin/env bash
# Deploy the fleet watcher: a small droplet that runs `lab fleet watch --once` every 60 s and ends
# the machines of any fleet run whose controller has been silent too long (Vast, RunPod, Salad).
# Immutable swap, no SSH: build a wheel, create the new droplet, wait for its heartbeat, then
# delete the older `lab-fleet-watcher` droplets.
#
#   deploy/fleet-watcher/deploy.sh [--dry-run]
#
# Requires doctl (authenticated), `uv`, envsubst, and this repo's venv (`uv sync --extra fleet`).
# Keys are read where `lab` reads them (env, else this repo's git-ignored .env):
#   R2        ~/.cloudflare/r2.credentials + LAB_R2_ENDPOINT / LAB_R2_BUCKET   (required)
#   Vast      $VAST_API_KEY, else ~/.config/vastai/vast_api_key
#   RunPod    $RUNPOD_API_KEY, else the file named by $RUNPOD_API_KEY_FILE
#   Salad     $SALAD_API_KEY, else $SALAD_API_KEY_FILE; plus $SALAD_ORG and $SALAD_PROJECT
# A missing provider key is fine: the watcher then leaves that provider out of its coverage.
#
# --dry-run makes no network call and creates nothing (no wheel build or upload, no doctl): it
# prints the doctl command and the rendered user-data with every secret masked. Secrets reach the
# droplet only as base64 inside the user-data and are never echoed; the pre-signed wheel URL counts
# as one.
set -euo pipefail

DRY_RUN=""
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  *) echo "usage: $0 [--dry-run]" >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || { echo "usage: $0 [--dry-run]" >&2; exit 2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"
cd "$REPO_ROOT"

say() { printf '\n=== %s\n' "$1"; }

DROPLET_NAME="lab-fleet-watcher-$(date -u +%Y%m%dT%H%M%SZ)"
REGION="nyc3"          # the scheduler's default
SIZE="s-1vcpu-1gb"
IMAGE="ubuntu-24-04-x64"
DROPLET_TAG="lab-fleet-watcher"
VERIFY_TIMEOUT_S="${LAB_DEPLOY_VERIFY_TIMEOUT_S:-600}"
START_EPOCH="$(date +%s)"

RENDERED=""
cleanup() { [[ -n "$RENDERED" ]] && rm -f "$RENDERED"; return 0; }
trap cleanup EXIT

say "preflight"
for tool in envsubst base64 python3 git; do
  command -v "$tool" >/dev/null || { echo "$tool not found on PATH" >&2; exit 1; }
done
if [[ -z "$DRY_RUN" ]]; then
  command -v doctl >/dev/null || { echo "doctl not found on PATH" >&2; exit 1; }
  command -v uv >/dev/null || { echo "uv not found on PATH" >&2; exit 1; }
fi

# A setting from the environment, else from this repo's .env (sourced in a subshell, so nothing
# leaks into this shell). Real env wins; blank means unset. LAB_DOTENV=0 turns the file off, as in
# lab itself.
dotenv_value() {
  local name="$1"
  [[ "${LAB_DOTENV:-1}" != "0" && -f "$REPO_ROOT/.env" ]] || return 0
  ( set -a; source "$REPO_ROOT/.env" 2>/dev/null; set +a; printf '%s' "${!name:-}" )
}
setting() {
  local name="$1" v="${!1:-}"
  [[ -n "$v" ]] || v="$(dotenv_value "$name")"
  printf '%s' "$v"
}
# The contents of the file a *_FILE setting names (`~` expanded), or nothing.
file_setting() {
  local path
  path="$(setting "$1")"
  path="${path/#\~/$HOME}"
  [[ -n "$path" && -f "$path" ]] && tr -d '\r\n' < "$path"
  return 0
}
first_of() { local v; for v in "$@"; do [[ -n "$v" ]] && { printf '%s' "$v"; return 0; }; done; return 0; }

LAB_R2_ENDPOINT="$(setting LAB_R2_ENDPOINT)"
LAB_R2_BUCKET="$(setting LAB_R2_BUCKET)"
[[ -n "$LAB_R2_ENDPOINT" ]] || { echo "LAB_R2_ENDPOINT not set (exported, or in this repo's .env)" >&2; exit 1; }
LAB_R2_BUCKET="${LAB_R2_BUCKET:-lab-artifacts}"
export LAB_R2_ENDPOINT LAB_R2_BUCKET

R2_CRED_FILE="${HOME}/.cloudflare/r2.credentials"
[[ -f "$R2_CRED_FILE" ]] || { echo "missing $R2_CRED_FILE" >&2; exit 1; }
AWS_ACCESS_KEY_ID="$(awk -F' *= *' '/aws_access_key_id/{print $2; exit}' "$R2_CRED_FILE")"
AWS_SECRET_ACCESS_KEY="$(awk -F' *= *' '/aws_secret_access_key/{print $2; exit}' "$R2_CRED_FILE")"
[[ -n "$AWS_ACCESS_KEY_ID" && -n "$AWS_SECRET_ACCESS_KEY" ]] || {
  echo "could not read aws_access_key_id/aws_secret_access_key from $R2_CRED_FILE" >&2; exit 1; }
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY

VAST_API_KEY="$(first_of "$(setting VAST_API_KEY)" \
  "$( [[ -f "$HOME/.config/vastai/vast_api_key" ]] && tr -d '\r\n' < "$HOME/.config/vastai/vast_api_key" || true )")"
RUNPOD_API_KEY="$(first_of "$(setting RUNPOD_API_KEY)" "$(file_setting RUNPOD_API_KEY_FILE)")"
SALAD_API_KEY="$(first_of "$(setting SALAD_API_KEY)" "$(file_setting SALAD_API_KEY_FILE)")"
SALAD_ORG="$(setting SALAD_ORG)"
SALAD_PROJECT="$(setting SALAD_PROJECT)"

COVERED=""
[[ -n "$VAST_API_KEY" ]] && COVERED+="vast "
[[ -n "$RUNPOD_API_KEY" ]] && COVERED+="runpod "
[[ -n "$SALAD_API_KEY" ]] && COVERED+="salad "
echo "preflight: providers with a key: ${COVERED:-none (the watcher would cover nothing)}"
[[ -n "$COVERED" ]] || { echo "refusing: no provider key found" >&2; exit 1; }
if [[ -n "$SALAD_API_KEY" ]] && { [[ -z "$SALAD_ORG" ]] || [[ -z "$SALAD_PROJECT" ]]; }; then
  # The watcher could not watch Salad, so its heartbeat could never cover every provider whose
  # key is written below, and step 4 would wait out its timeout with a new droplet billing.
  echo "refusing: SALAD_API_KEY is set but SALAD_ORG/SALAD_PROJECT are not, so the watcher could not watch Salad; set both, or unset SALAD_API_KEY (and SALAD_API_KEY_FILE) to deploy without Salad" >&2
  exit 1
fi
# What the new watcher's heartbeat must cover, exactly, before the old one is retired: every
# provider whose key goes into its environment (its heartbeat names only what it listed whole).
EXPECTED="${COVERED% }"
EXPECTED="${EXPECTED// /,}"

say "1. wheel"
if [[ -n "$DRY_RUN" ]]; then
  WHEEL_VERSION="0.0.0.dry-run"
  WHEEL_URL="https://dry-run.invalid/laboratory-${WHEEL_VERSION}-py3-none-any.whl?signature=dry-run"
  echo "[dry-run] uv build --wheel; upload to fleet/_watcher/wheels/; pre-sign a 1 h GET (skipped)"
else
  WHEEL_DIR="$(mktemp -d)"
  trap 'rm -rf "$WHEEL_DIR"; cleanup' EXIT
  uv build --wheel --out-dir "$WHEEL_DIR" >/dev/null
  WHEEL="$(ls "$WHEEL_DIR"/laboratory-*.whl)"
  WHEEL_VERSION="$(basename "$WHEEL" | cut -d- -f2)"
  echo "built $(basename "$WHEEL") (version $WHEEL_VERSION)"
  WHEEL_URL="$(uv run --quiet python "$SCRIPT_DIR/r2_helper.py" upload-presign "$WHEEL")"
  [[ -n "$WHEEL_URL" ]] || { echo "could not upload/pre-sign the wheel" >&2; exit 1; }
  echo "uploaded to fleet/_watcher/wheels/ (pre-signed URL not shown)"
fi

say "2. render cloud-init"
b64() { base64 | tr -d '\n'; }
ENV_TEXT=""
add_env() { [[ -n "$2" ]] && ENV_TEXT+="$1=$2"$'\n'; return 0; }
add_env LAB_R2_ENDPOINT "$LAB_R2_ENDPOINT"
add_env LAB_R2_BUCKET "$LAB_R2_BUCKET"
add_env LAB_FLEET_WATCHER_ID "$DROPLET_NAME"
add_env AWS_ACCESS_KEY_ID "$AWS_ACCESS_KEY_ID"
add_env AWS_SECRET_ACCESS_KEY "$AWS_SECRET_ACCESS_KEY"
add_env VAST_API_KEY "$VAST_API_KEY"
add_env RUNPOD_API_KEY "$RUNPOD_API_KEY"
add_env SALAD_API_KEY "$SALAD_API_KEY"
add_env SALAD_ORG "$SALAD_ORG"
add_env SALAD_PROJECT "$SALAD_PROJECT"
ENV_B64="$(printf '%s' "$ENV_TEXT" | b64)"
WHEEL_URL_B64="$(printf '%s' "$WHEEL_URL" | b64)"
SERVICE_B64="$(b64 < "$SCRIPT_DIR/lab-fleet-watch.service")"
TIMER_B64="$(b64 < "$SCRIPT_DIR/lab-fleet-watch.timer")"
unset ENV_TEXT
RENDERED="$(mktemp)"
chmod 600 "$RENDERED"
DROPLET_NAME="$DROPLET_NAME" ENV_B64="$ENV_B64" WHEEL_URL_B64="$WHEEL_URL_B64" \
  SERVICE_B64="$SERVICE_B64" TIMER_B64="$TIMER_B64" \
  envsubst '$DROPLET_NAME $ENV_B64 $WHEEL_URL_B64 $SERVICE_B64 $TIMER_B64' \
  < "$SCRIPT_DIR/cloud-init.yaml.tmpl" > "$RENDERED"

DOCTL_CREATE=(doctl compute droplet create "$DROPLET_NAME" --region "$REGION" --size "$SIZE"
  --image "$IMAGE" --tag-names "$DROPLET_TAG" --user-data-file "$RENDERED" --wait
  --format ID --no-header)

if [[ -n "$DRY_RUN" ]]; then
  # Test hook, dry-run only: keep the unmasked render so a test can decode it.
  [[ -z "${LAB_FLEET_WATCHER_RENDER_TO:-}" ]] || install -m 600 "$RENDERED" "$LAB_FLEET_WATCHER_RENDER_TO"
  say "3. [dry-run] create droplet (secrets masked)"
  echo "[dry-run] ${DOCTL_CREATE[*]}"
  echo "[dry-run] rendered user-data:"
  # Mask the whole blobs first, then every raw secret and its base64, so no fragment survives.
  MASK_BLOBS="$ENV_B64"$'\n'"$WHEEL_URL_B64" \
  MASK_VALUES="$VAST_API_KEY"$'\n'"$RUNPOD_API_KEY"$'\n'"$SALAD_API_KEY"$'\n'"$AWS_ACCESS_KEY_ID"$'\n'"$AWS_SECRET_ACCESS_KEY" \
    python3 -c '
import base64, os, sys
text = sys.stdin.read()
vals = [v for v in os.environ["MASK_VALUES"].split("\n") if v]
for v in os.environ["MASK_BLOBS"].split("\n") + vals + [base64.b64encode(v.encode()).decode() for v in vals]:
    if v:
        text = text.replace(v, "***")
sys.stdout.write(text)
' < "$RENDERED"
  echo "[dry-run] then wait <= ${VERIFY_TIMEOUT_S}s for fleet/_watcher/heartbeat.json from this droplet (watcher_id) at the wheel's lab_version covering exactly providers $EXPECTED, and delete older $DROPLET_TAG droplets"
  exit 0
fi

say "3. create droplet"
NEW_ID="$("${DOCTL_CREATE[@]}")" || NEW_ID=""
if [[ ! "$NEW_ID" =~ ^[0-9]+$ ]]; then
  NEW_ID="$(doctl compute droplet list --tag-name "$DROPLET_TAG" --format ID,Name --no-header 2>/dev/null \
    | awk -v n="$DROPLET_NAME" '$2==n{print $1}')" || NEW_ID=""
fi
[[ "$NEW_ID" =~ ^[0-9]+$ ]] || {
  echo "droplet create did not return an id and '$DROPLET_NAME' was not found by name; check the DO console, it may exist and be billing" >&2
  exit 1; }
echo "new droplet id: $NEW_ID ($DROPLET_NAME)"

say "4. wait for its heartbeat (version $WHEEL_VERSION, watcher_id $DROPLET_NAME, providers $EXPECTED)"
deadline=$(( START_EPOCH + VERIFY_TIMEOUT_S ))
verified=""
while (( $(date +%s) < deadline )); do
  if uv run --quiet python "$SCRIPT_DIR/r2_helper.py" heartbeat-ok "$START_EPOCH" "$WHEEL_VERSION" "$DROPLET_NAME" "$EXPECTED"; then
    verified=1; break
  fi
  sleep 10
done
if [[ -z "$verified" ]]; then
  echo "no heartbeat from $DROPLET_NAME with lab_version $WHEEL_VERSION covering exactly providers $EXPECTED (listed whole) within ${VERIFY_TIMEOUT_S}s. Older watchers were NOT deleted. The new droplet $NEW_ID ($DROPLET_NAME) is left for inspection and is billing: delete it with 'doctl compute droplet delete $NEW_ID --force' once you have looked." >&2
  exit 1
fi
echo "heartbeat confirmed"

say "5. delete older watcher droplets"
while read -r id name; do
  [[ "$id" =~ ^[0-9]+$ && "$name" != "$DROPLET_NAME" && "$name" == lab-fleet-watcher-* ]] || continue
  echo "deleting $name ($id)"
  doctl compute droplet delete "$id" --force
done < <(doctl compute droplet list --tag-name "$DROPLET_TAG" --format ID,Name --no-header)
echo "done: $DROPLET_NAME is the fleet watcher"
