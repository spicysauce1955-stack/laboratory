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
from typing import Any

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
    both = ["vast", "runpod"]
    assert r2_helper.check_heartbeat(hb(), since, "1.2.3", "w-new", both) == 0
    assert r2_helper.check_heartbeat(hb(), since, "1.2.3", "w-new", ["runpod", "vast"]) == 0
    # an old watcher of the same version with a fresh `at`: not accepted
    assert r2_helper.check_heartbeat(hb(watcher_id="w-old"), since, "1.2.3", "w-new", both) == 1
    assert r2_helper.check_heartbeat(hb(watcher_id=None), since, "1.2.3", "w-new", both) == 1
    assert r2_helper.check_heartbeat(hb(lab_version="1.2.2"), since, "1.2.3", "w-new", both) == 1
    assert r2_helper.check_heartbeat(hb(at="2025-12-31T23:00:00Z"), since, "1.2.3", "w-new",
                                     both) == 1
    assert r2_helper.check_heartbeat(None, since, "1.2.3", "w-new", both) == 1
    # a watcher that holds no provider's key looks healthy but watches nothing: not accepted
    for providers in ([], None, "vast", [""], [1]):
        assert r2_helper.check_heartbeat(hb(providers=providers), since, "1.2.3", "w-new",
                                         both) == 1
    no_key = json.loads(hb())
    del no_key["providers"]
    assert r2_helper.check_heartbeat(json.dumps(no_key), since, "1.2.3", "w-new", both) == 1
    assert r2_helper.check_heartbeat(hb(providers=["salad"]), since, "1.2.3", "w-new",
                                     ["salad"]) == 0
    # final review, minor 5: a watcher covering less (or other) than every provider whose key
    # the deploy wrote is not accepted -- one whose RunPod key failed to land, or whose Salad
    # listing is refused, lists only the rest
    for providers in (["vast"], ["runpod"], ["vast", "salad"], ["vast", "runpod", "salad"]):
        assert r2_helper.check_heartbeat(hb(providers=providers), since, "1.2.3", "w-new",
                                         both) == 1, providers
    assert r2_helper.check_heartbeat(hb(), since, "1.2.3", "w-new", []) == 1
    # the command line: the expected providers are its fifth argument (a comma list)
    assert r2_helper.main(["r2_helper.py", "heartbeat-ok", "0", "1.2.3", "w-new"]) == 2


def _fake_tools(tmp_path: Path, hb_exit: int) -> tuple[Path, Path]:
    """doctl/uv/sleep stubs for a *real* (not dry) deploy that never leaves this machine: the
    build makes an empty wheel, upload-presign prints a fake URL, ``heartbeat-ok`` records its
    arguments and answers ``hb_exit``, doctl creates droplet 123456 and lists one old watcher,
    and every call is logged."""
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    (bindir / "uv").write_text(f"""#!/bin/sh
echo "uv $*" >> "{log}"
case "$1" in
  build)
    while [ $# -gt 0 ]; do [ "$1" = "--out-dir" ] && out="$2"; shift; done
    : > "$out/laboratory-1.2.3-py3-none-any.whl"; exit 0;;
  run)
    case "$*" in
      *upload-presign*) printf 'https://fake.invalid/w.whl?sig=x'; exit 0;;
      *heartbeat-ok*) exit {hb_exit};;
    esac;;
esac
exit 99
""")
    (bindir / "doctl").write_text(f"""#!/bin/sh
echo "doctl $*" >> "{log}"
case "$*" in
  "compute droplet create"*) echo 123456; exit 0;;
  "compute droplet list"*) echo "111 lab-fleet-watcher-20250101T000000Z"; exit 0;;
  "compute droplet delete"*) exit 0;;
esac
exit 99
""")
    (bindir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for name in ("uv", "doctl", "sleep"):
        (bindir / name).chmod(0o755)
    return bindir, log


def _run_real(tmp_path: Path, hb_exit: int, **env_kw: str) -> tuple[Any, list[str]]:
    bindir, log = _fake_tools(tmp_path, hb_exit)
    home = tmp_path / "home"
    (home / ".cloudflare").mkdir(parents=True)
    (home / ".cloudflare" / "r2.credentials").write_text(
        "[default]\n"
        f"aws_access_key_id = {SECRETS['AWS_ACCESS_KEY_ID']}\n"
        f"aws_secret_access_key = {SECRETS['AWS_SECRET_ACCESS_KEY']}\n"
    )
    env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
           "LAB_DOTENV": "0", "LAB_DEPLOY_VERIFY_TIMEOUT_S": "2", **SECRETS, **PLAIN, **env_kw}
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        env.pop(name)  # read from the credentials file, as deploy.sh does
    proc = subprocess.run(["bash", str(DEPLOY)], env=env, capture_output=True, text=True,
                          timeout=60)
    calls = log.read_text().splitlines() if log.exists() else []
    return proc, calls


def test_deploy_requires_the_heartbeat_to_cover_every_provider_it_wrote_keys_for(
    tmp_path: Path,
) -> None:
    """Final review, minor 5: the deploy hands ``heartbeat-ok`` the providers whose keys it
    wrote into the new watcher's environment, and the helper accepts only a heartbeat covering
    exactly those -- so the old droplet is retired only for one that covers as much. With a key
    left out, the expectation shrinks with it; a heartbeat that never covers it all retires
    nothing. Every tool is a stub: nothing leaves this machine."""
    proc, calls = _run_real(tmp_path / "all", 0)
    assert proc.returncode == 0, proc.stderr
    checks = [c for c in calls if "heartbeat-ok" in c]
    assert checks and checks[0].split()[-1] == "vast,runpod,salad"
    assert "doctl compute droplet delete 111 --force" in calls
    out = proc.stdout + proc.stderr
    assert all(raw not in out for raw in SECRETS.values())

    proc, calls = _run_real(tmp_path / "no-runpod", 0, RUNPOD_API_KEY="")
    assert proc.returncode == 0, proc.stderr
    assert [c for c in calls if "heartbeat-ok" in c][0].split()[-1] == "vast,salad"

    proc, calls = _run_real(tmp_path / "never", 1)
    assert proc.returncode == 1
    assert "covering exactly providers vast,runpod,salad" in proc.stderr
    assert not any("droplet delete" in c for c in calls)


def test_dry_run_names_the_providers_it_will_require_and_refuses_salad_without_scope(
    tmp_path: Path,
) -> None:
    for sub_dir in ("ok", "no-scope"):
        (tmp_path / sub_dir).mkdir()
    proc, log = _run_dry(tmp_path / "ok")
    assert proc.returncode == 0, proc.stderr
    assert "covering exactly providers vast,runpod,salad" in proc.stdout

    # a Salad key without its org and project: the watcher could never cover Salad, so the
    # deploy is refused before anything is built or created
    proc, log = _run_dry(tmp_path / "no-scope", {"SALAD_ORG": ""})
    assert proc.returncode == 1
    assert "SALAD_ORG/SALAD_PROJECT" in proc.stderr
    assert not log.exists()
