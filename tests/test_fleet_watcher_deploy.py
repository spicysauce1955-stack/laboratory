"""deploy/fleet-watcher: the watcher droplet's template, units and `deploy.sh --dry-run`.

No network, no real doctl/uv/cloud: `doctl` and `uv` are stubs on PATH that record a call and
fail, so a dry run that reaches for either (or any network) is caught.
"""

from __future__ import annotations

import base64
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import yaml

DIR = Path(__file__).resolve().parents[1] / "deploy" / "fleet-watcher"
DEPLOY = DIR / "deploy.sh"

SECRETS = {
    "VAST_API_KEY": "fake-vast-key-AAAA1111",
    "RUNPOD_API_KEY": "fake-runpod-key-BBBB2222",
    "SALAD_API_KEY": "fake-salad-key-CCCC3333",
    "AWS_ACCESS_KEY_ID": "fakeR2accessIDDDD4444",
    "AWS_SECRET_ACCESS_KEY": "fakeR2secretEEEE5555",
}
PLAIN = {
    "SALAD_ORG": "fake-org",
    "SALAD_PROJECT": "fake-project",
    "LAB_R2_ENDPOINT": "https://example.invalid",
    "LAB_R2_BUCKET": "fake-bucket",
}


def _b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def _stubs(tmp_path: Path) -> tuple[Path, Path]:
    """A PATH dir with doctl/uv/lab stubs that log a call and fail; returns (dir, call log)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("doctl", "uv", "lab", "python3-net"):
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 99\n')
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return bindir, log


def _run_dry(tmp_path: Path, extra_env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    bindir, log = _stubs(tmp_path)
    home = tmp_path / "home"
    (home / ".cloudflare").mkdir(parents=True)
    (home / ".cloudflare" / "r2.credentials").write_text(
        "[default]\n"
        f"aws_access_key_id = {SECRETS['AWS_ACCESS_KEY_ID']}\n"
        f"aws_secret_access_key = {SECRETS['AWS_SECRET_ACCESS_KEY']}\n"
    )
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(home),
        "LAB_DOTENV": "0",
        "VAST_API_KEY": SECRETS["VAST_API_KEY"],
        "RUNPOD_API_KEY": SECRETS["RUNPOD_API_KEY"],
        "SALAD_API_KEY": SECRETS["SALAD_API_KEY"],
        **PLAIN,
        **(extra_env or {}),
    }
    proc = subprocess.run(
        ["bash", str(DEPLOY), "--dry-run"], env=env, capture_output=True, text=True, timeout=60
    )
    return proc, log


def _render_vars() -> dict[str, str]:
    return {
        "DROPLET_NAME": "lab-fleet-watcher-20260101T000000Z",
        "ENV_B64": _b64("X=1\n"),
        "WHEEL_URL_B64": _b64("https://x.invalid/w.whl"),
        "SERVICE_B64": _b64("s"),
        "TIMER_B64": _b64("t"),
    }


def test_template_renders_without_unfilled_vars() -> None:
    tmpl = (DIR / "cloud-init.yaml.tmpl").read_text()
    wanted = _render_vars()
    # every placeholder the template uses is one deploy.sh fills
    used = set(re.findall(r"\$([A-Z0-9_]+)", tmpl))
    assert used == set(wanted)
    out = subprocess.run(
        ["envsubst"], input=tmpl, env={**wanted, "PATH": os.environ["PATH"]},
        capture_output=True, text=True, check=True,
    ).stdout
    assert not re.search(r"\$[A-Za-z_{]", out)
    doc = yaml.safe_load(out)
    assert doc["hostname"] == wanted["DROPLET_NAME"]
    paths = {f["path"]: f for f in doc["write_files"]}
    assert paths["/etc/lab-fleet-watcher.env"]["permissions"] == "0600"
    assert all(f["encoding"] == "b64" for f in doc["write_files"])
    runcmd = " ".join(str(c) for c in doc["runcmd"])
    assert "/opt/lab-fleet-watcher" in runcmd and "laboratory[fleet]" in runcmd
    assert "enable --now lab-fleet-watch.timer" in runcmd


def test_secrets_only_base64_in_user_data(tmp_path: Path) -> None:
    rendered = tmp_path / "user-data.yaml"
    proc, log = _run_dry(tmp_path, {"LAB_FLEET_WATCHER_RENDER_TO": str(rendered)})
    assert proc.returncode == 0, proc.stderr
    assert not log.exists(), log.read_text()
    text = rendered.read_text()
    doc = yaml.safe_load(text)
    for name, raw in SECRETS.items():
        assert raw not in text, f"{name} appears raw in the user-data"
    env_file = base64.b64decode(
        {f["path"]: f for f in doc["write_files"]}["/etc/lab-fleet-watcher.env"]["content"]
    ).decode()
    for name, raw in SECRETS.items():
        assert f"{name}={raw}\n" in env_file
    for name, raw in PLAIN.items():
        assert f"{name}={raw}\n" in env_file
    assert f"LAB_FLEET_WATCHER_ID={doc['hostname']}\n" in env_file
    assert doc["hostname"].startswith("lab-fleet-watcher-")
    # the blob itself is what appears in the user-data
    assert _b64(env_file) in text


def test_missing_provider_keys_are_left_out_but_r2_is_required(tmp_path: Path) -> None:
    rendered = tmp_path / "ud.yaml"
    proc, _ = _run_dry(
        tmp_path,
        {
            "LAB_FLEET_WATCHER_RENDER_TO": str(rendered),
            "VAST_API_KEY": "",
            "RUNPOD_API_KEY": "",
            "VAST_API_KEY_FILE": str(tmp_path / "nope"),
        },
    )
    # the real ~/.config/vastai file is under the tmp HOME, so absent too
    assert proc.returncode == 0, proc.stderr
    doc = yaml.safe_load(rendered.read_text())
    env_file = base64.b64decode(
        {f["path"]: f for f in doc["write_files"]}["/etc/lab-fleet-watcher.env"]["content"]
    ).decode()
    assert "VAST_API_KEY" not in env_file and "RUNPOD_API_KEY" not in env_file
    assert f"SALAD_API_KEY={SECRETS['SALAD_API_KEY']}\n" in env_file
    assert "LAB_R2_ENDPOINT=" in env_file

    (tmp_path / "second").mkdir()
    proc2, _ = _run_dry(tmp_path / "second", {"LAB_R2_ENDPOINT": ""})
    assert proc2.returncode != 0


def test_dry_run_masks_secrets(tmp_path: Path) -> None:
    proc, log = _run_dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout + proc.stderr
    for raw in SECRETS.values():
        assert raw not in out
        assert _b64(raw) not in out
    assert "doctl compute droplet create lab-fleet-watcher-" in out
    assert "--size s-1vcpu-1gb" in out and "--image ubuntu-24-04-x64" in out
    assert "--tag-names lab-fleet-watcher" in out
    assert "***" in out
    # no doctl, uv, network or wheel upload in a dry run
    assert not log.exists(), log.read_text()


def test_service_command_pinned() -> None:
    service = (DIR / "lab-fleet-watch.service").read_text()
    execs = [ln for ln in service.splitlines() if ln.startswith("ExecStart=")]
    assert execs == [
        "ExecStart=/opt/lab-fleet-watcher/bin/lab fleet watch --once --providers vast,runpod,salad"
    ]
    assert "TimeoutStartSec=50" in service.splitlines()
    assert "EnvironmentFile=/etc/lab-fleet-watcher.env" in service.splitlines()
    timer = (DIR / "lab-fleet-watch.timer").read_text().splitlines()
    assert "OnUnitActiveSec=60" in timer and "Persistent=true" in timer


def test_helper_compiles_and_deploy_script_parses() -> None:
    subprocess.run(["bash", "-n", str(DEPLOY)], check=True)
    subprocess.run([sys.executable, "-m", "py_compile", str(DIR / "r2_helper.py")], check=True)


def test_heartbeat_check_requires_this_droplets_watcher_id() -> None:
    import json

    sys.path.insert(0, str(DIR))
    try:
        import r2_helper
    finally:
        sys.path.remove(str(DIR))

    def hb(**kw: object) -> str:
        base = {"at": "2026-01-01T00:10:00+00:00", "lab_version": "1.2.3", "watcher_id": "w-new",
                "providers": ["vast", "runpod"]}
        return json.dumps({**base, **kw})

    since = 1767225600.0  # 2026-01-01T00:00:00Z
    assert r2_helper.check_heartbeat(hb(), since, "1.2.3", "w-new") == 0
    # an old watcher of the same version with a fresh `at`: not accepted
    assert r2_helper.check_heartbeat(hb(watcher_id="w-old"), since, "1.2.3", "w-new") == 1
    assert r2_helper.check_heartbeat(hb(watcher_id=None), since, "1.2.3", "w-new") == 1
    assert r2_helper.check_heartbeat(hb(lab_version="1.2.2"), since, "1.2.3", "w-new") == 1
    assert r2_helper.check_heartbeat(hb(at="2025-12-31T23:00:00Z"), since, "1.2.3", "w-new") == 1
    assert r2_helper.check_heartbeat(None, since, "1.2.3", "w-new") == 1
    # a watcher that holds no provider's key looks healthy but watches nothing: not accepted
    for providers in ([], None, "vast", [""], [1]):
        assert r2_helper.check_heartbeat(hb(providers=providers), since, "1.2.3", "w-new") == 1
    no_key = json.loads(hb())
    del no_key["providers"]
    assert r2_helper.check_heartbeat(json.dumps(no_key), since, "1.2.3", "w-new") == 1
    assert r2_helper.check_heartbeat(hb(providers=["salad"]), since, "1.2.3", "w-new") == 0
