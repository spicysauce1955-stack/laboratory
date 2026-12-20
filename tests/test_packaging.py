"""The lab must work as an INSTALLED package, with no laboratory checkout in sight.

This is the regression guard for the packaged-release model: it builds the wheel, installs it
into a throwaway venv, scaffolds a fresh git repo with `lab init`, and runs a real local job
there. Any future assumption that the lab lives beside the experiment fails here rather than in
a researcher's terminal.

Run it deliberately (excluded from the default suite):

    uv run pytest -m packaging -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise AssertionError(
            f"{' '.join(cmd)} failed ({proc.returncode})\nSTDOUT:\n{proc.stdout}\n"
            f"STDERR:\n{proc.stderr}"
        )
    return proc.stdout


@pytest.mark.packaging
def test_installed_wheel_scaffolds_and_runs_a_job(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    _run(["uv", "build", "--wheel", "-o", str(dist)], cwd=REPO)
    wheels = list(dist.glob("*.whl"))
    assert len(wheels) == 1, f"expected one wheel, got {wheels}"

    venv = tmp_path / "venv"
    # Pin the interpreter: bare `uv venv` picks whatever python is on PATH, which on this box is
    # a 3.11 that cannot satisfy the package's requires-python.
    _run(["uv", "venv", "--python", sys.executable, str(venv)], cwd=tmp_path)
    bin_dir = venv / ("Scripts" if sys.platform == "win32" else "bin")
    _run(
        ["uv", "pip", "install", "--python", str(bin_dir / "python"), str(wheels[0])],
        cwd=tmp_path,
    )

    lab = str(bin_dir / "lab")
    project = tmp_path / "project"
    project.mkdir()
    # A real researcher project: uv-managed (the lab hashes uv.lock for env provenance) and a git
    # repo (it pins commits for code provenance). Its own deps are irrelevant here — the job runs
    # under the venv python that has the lab installed.
    (project / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        "dependencies = []\n"
    )
    _run(["uv", "lock"], cwd=project)
    _run(["git", "init", "-q", "."], cwd=project)
    _run(["git", "config", "user.email", "test@example.com"], cwd=project)
    _run(["git", "config", "user.name", "test"], cwd=project)

    # The installed CLI must not need the source tree: run with cwd=project and an environment
    # that says nothing about REPO.
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    env.pop("LAB_REPO_DIR", None)
    env.pop("VIRTUAL_ENV", None)
    # lab.events must work from the installed wheel with no checkout on sys.path; point it at a
    # scratch dir so this test doesn't write into the developer's real ~/.lab/events.
    env["LAB_EVENTS_DIR"] = str(tmp_path / "events")

    _run([lab, "init"], cwd=project, env=env)
    assert (project / ".mcp.json").is_file()
    assert (project / ".claude" / "skills" / "laboratory" / "SKILL.md").is_file()
    assert (project / "experiments" / "example.py").is_file()

    # Provenance is fail-closed: a job needs a commit to pin.
    _run(["git", "add", "-A"], cwd=project, env=env)
    _run(["git", "commit", "-qm", "scaffold"], cwd=project, env=env)

    out = _run(
        [lab, "submit", "-c", f"{bin_dir / 'python'} experiments/example.py", "--seed", "3"],
        cwd=project,
        env=env,
    )
    job_id = json.loads(out)["job_id"]
    _run([lab, "wait", job_id, "--timeout", "5m"], cwd=project, env=env)

    manifest = json.loads((project / "runs" / job_id / "manifest.json").read_text())
    assert manifest["status"] == "succeeded", manifest.get("end_reason")
    assert manifest["lab_version"], "the installed lab must stamp its version"
    assert manifest["run"]["seed"] == 3

    check = subprocess.run([lab, "init", "--check"], cwd=project, env=env, capture_output=True)
    assert check.returncode == 0, check.stdout

    # lab.events must be a real base dependency, not something only present in this checkout —
    # the same class of failure this whole test module exists to catch.
    ledger = sorted((tmp_path / "events").glob("*.jsonl"))
    assert ledger, "the installed wheel must write its ledger with no checkout on sys.path"
    records = [json.loads(line) for p in ledger for line in p.read_text().splitlines()]
    assert any(r.get("phase") == "open" and r.get("action") == "submit" for r in records)


@pytest.mark.packaging
def test_built_artifacts_carry_the_skill_payload(tmp_path: Path) -> None:
    """Build the way the release workflow does, and check the skill is actually in there.

    `.claude/skills/laboratory` symlinks into the scaffold so this repo's own sessions read the
    file the package ships. Hatchling's sdist walker resolves that symlink and then skips the real
    directory, and `uv build` with no flags builds the wheel FROM the sdist — so v0.5.1 through
    v0.6.1 published wheels with no skill in them, and `lab init` scaffolded none. The other
    guards all missed it: `test_skill_ships_in_the_payload` reads the source tree through
    `importlib.resources`, and the wheel test above builds with `--wheel`, which walks the tree
    directly and is not affected. Only a bare `uv build` reproduces the release path.
    """
    import tarfile
    import zipfile

    dist = tmp_path / "dist"
    _run(["uv", "build", "-o", str(dist)], cwd=REPO)

    (sdist,) = list(dist.glob("*.tar.gz"))
    with tarfile.open(sdist) as tar:
        sdist_skill = [n for n in tar.getnames() if n.endswith("skills/laboratory/SKILL.md")]
    assert sdist_skill, f"the sdist carries no skill: {sorted(dist.iterdir())}"

    (wheel,) = list(dist.glob("*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
        wheel_skill = [n for n in names if n.endswith("skills/laboratory/SKILL.md")]
        examples = [n for n in names if "skills/laboratory/examples/" in n]
        text = zf.read(wheel_skill[0]).decode() if wheel_skill else ""
    assert wheel_skill, (
        "the wheel built from the sdist carries no skill — `lab init` would ship none"
    )
    assert examples, "the skill's examples/ walkthroughs are missing from the wheel"
    assert "mcp__lab__submit" in text, "the packaged SKILL.md is not the real skill"


@pytest.mark.packaging
def test_wheel_ships_the_openshift_wrapper_and_imports_without_the_extra(tmp_path: Path) -> None:
    """The in-pod wrapper is read as a file (the controller mounts it as a ConfigMap), so it must
    be in the wheel; and the laptop-side modules must import with no `kubernetes` installed --
    `lab.openshift.client` and `lab.openshift.kube` import it only inside function bodies."""
    import zipfile

    dist = tmp_path / "dist"
    _run(["uv", "build", "--wheel", "-o", str(dist)], cwd=REPO)
    (wheel,) = list(dist.glob("*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        assert "lab/openshift/wrapper.py" in zf.namelist()

    venv = tmp_path / "venv"
    _run(["uv", "venv", "--python", sys.executable, str(venv)], cwd=tmp_path)
    py = str(venv / ("Scripts" if sys.platform == "win32" else "bin") / "python")
    _run(["uv", "pip", "install", "--python", py, str(wheel)], cwd=tmp_path)
    code = (
        "import sys, importlib.util\n"
        "assert importlib.util.find_spec('kubernetes') is None, 'extra must not be installed'\n"
        "import lab.backends.openshift, lab.openshift.client, lab.openshift.kube\n"
        "assert 'kubernetes' not in sys.modules, 'kubernetes imported at import time'\n"
        "from lab.openshift import wrapper\n"
        "print('ok')\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    assert _run([py, "-I", "-c", code], cwd=tmp_path, env=env).strip() == "ok"


@pytest.mark.packaging
def test_wheel_ships_the_fleet_worker_and_the_loop_imports_with_only_the_fleet_extra(
    tmp_path: Path,
) -> None:
    """A fleet run's machines download ``lab/fleet/worker.py`` as a file (the loop uploads it to
    R2 and the onstart fetches it), so it must be in the wheel; and the laptop side -- the
    backend that spawns the loop and the loop itself (``python -m lab.fleet.loop``) -- must
    import from the installed wheel with the ``fleet`` extra and nothing else: no SkyPilot, no
    other cloud's extra (final review minor 20). RunPod's adapter needs ``requests``, from the
    extra -- imported only when a session is built, never at import time."""
    import zipfile

    dist = tmp_path / "dist"
    _run(["uv", "build", "--wheel", "-o", str(dist)], cwd=REPO)
    (wheel,) = list(dist.glob("*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        assert "lab/fleet/worker.py" in zf.namelist()

    venv = tmp_path / "venv"
    _run(["uv", "venv", "--python", sys.executable, str(venv)], cwd=tmp_path)
    py = str(venv / ("Scripts" if sys.platform == "win32" else "bin") / "python")
    _run(["uv", "pip", "install", "--python", py, f"{wheel}[fleet]"], cwd=tmp_path)
    code = (
        "import importlib.util, sys\n"
        "assert importlib.util.find_spec('vastai') is not None, 'the fleet extra is missing'\n"
        "assert importlib.util.find_spec('boto3') is not None, 'the fleet extra is missing'\n"
        "assert importlib.util.find_spec('requests') is not None, 'the fleet extra is missing'\n"
        "assert importlib.util.find_spec('sky') is None, 'only the fleet extra may be installed'\n"
        "import lab.backends.fleet, lab.fleet.loop, lab.fleet.providers.runpod as rp\n"
        "assert 'requests' not in sys.modules, 'requests imported at import time'\n"
        "assert type(rp._new_session()).__name__ == 'Session'\n"
        "from lab.fleet import worker\n"
        "print('ok')\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    assert _run([py, "-I", "-c", code], cwd=tmp_path, env=env).strip() == "ok"


@pytest.mark.packaging
def test_the_worker_sdk_imports_alone_from_the_installed_wheel(tmp_path: Path) -> None:
    """`lab.workload` runs inside every worker pod, in the researcher's own environment: from
    the installed wheel it must import with nothing heavy behind it -- no `kubernetes`,
    `pydantic`, `sky`, `boto3` or `hydra` (it is stdlib plus `lab.experiment`), and its public
    names must be there (docs/COMPATIBILITY.md freezes them)."""
    dist = tmp_path / "dist"
    _run(["uv", "build", "--wheel", "-o", str(dist)], cwd=REPO)
    (wheel,) = list(dist.glob("*.whl"))
    venv = tmp_path / "venv"
    _run(["uv", "venv", "--python", sys.executable, str(venv)], cwd=tmp_path)
    py = str(venv / ("Scripts" if sys.platform == "win32" else "bin") / "python")
    _run(["uv", "pip", "install", "--python", py, str(wheel)], cwd=tmp_path)
    code = (
        "import sys\n"
        "import lab.workload as wl\n"
        "heavy = [m for m in ('kubernetes', 'pydantic', 'sky', 'boto3', 'hydra')\n"
        "         if m in sys.modules]\n"
        "assert not heavy, f'lab.workload imported {heavy}'\n"
        "assert set(wl.__all__) == {'IDLE_EXIT_S', 'SELF_FENCE_EXIT_CODE', 'Item',\n"
        "                           'WorkloadUnavailable', 'items'}, wl.__all__\n"
        "assert (wl.RESULT_FILES_MAX, wl.MAX_WORKER_BYTES) == (10_000, 4 << 20)\n"
        "print('ok')\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    assert _run([py, "-I", "-c", code], cwd=tmp_path, env=env).strip() == "ok"
