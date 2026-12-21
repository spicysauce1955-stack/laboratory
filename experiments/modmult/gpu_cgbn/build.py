"""Build ``chain.cu`` (our kernels on NVIDIA's CGBN) with nvcc into a cubin for one ``sm_XY``.

* **nvcc:** the first of ``$MODMULT_NVCC``, ``nvcc`` on ``PATH``, ``$CUDA_HOME/bin/nvcc``,
  ``/usr/local/cuda/bin/nvcc`` that lists the target architecture (``nvcc --list-gpu-arch``); if
  none does, NVIDIA's own redistributable ``cuda_nvcc`` archive at a pinned version and SHA-256
  (``NVCC_REDIST``, ~81 MB) is downloaded once into ``<nvcc home>/cuda_nvcc-<version>/`` (set
  ``MODMULT_NVCC_FETCH=0`` to forbid that). ``<nvcc home>`` is ``$MODMULT_NVCC_HOME`` or
  ``~/.cache/lab-modmult``, deliberately *not* ``$MODMULT_CACHE_DIR``: pointing the tune/cubin
  cache somewhere fresh (as tests do) must not cost another 81 MB download. The
  ``nvidia-cuda-nvcc-cu12`` *pip wheel* is no substitute: it ships ``ptxas`` and libnvvm but no
  ``nvcc``/``cicc``/``cudafe++``.
* nvcc preprocesses with the host compiler even for ``-cubin``, so ``g++``/``gcc`` must exist.
* Headers: the redistributable nvcc has no ``cuda_runtime.h``/``cuda.h``; they come from the
  ``nvidia-cuda-runtime-cu12`` wheel (already a dependency for gpu-own). A toolkit nvcc uses its
  own.
* **Cache:** ``<cache>/cgbn/chain-<key>-sm_<cc>.cubin`` where ``<key>`` hashes the kernel source,
  every vendored CGBN header, the nvcc version and the flags. ``<cache>`` is ``$MODMULT_CACHE_DIR``
  or ``~/.cache/lab-modmult`` (shared with the gpu-own autotune cache).
* **A failed fetch is remembered** in ``<nvcc home>/cuda_nvcc-<version>.fetch-failed`` (time +
  reason) for ``FETCH_RETRY_AFTER_S``: on a box whose network cannot deliver 81 MB, every later
  task falls straight back to gpu-own instead of retrying the download. Delete the file to retry.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "chain.cu"
CGBN_DIR = HERE / "cgbn"
CGBN_COMMIT = "114601b07ae8c3e4d46b250208ea8d9def7a12f0"  # github.com/NVlabs/CGBN master (vendored)
FLAGS = ("-cubin", "-O3", "-std=c++17", "-allow-unsupported-compiler")
SYSTEM_NVCC = Path("/usr/local/cuda/bin/nvcc")

# NVIDIA's redistributable nvcc (from redistrib_12.9.1.json), same release as the NVRTC wheel.
NVCC_REDIST = {
    "version": "12.9.86",
    "url": "https://developer.download.nvidia.com/compute/cuda/redist/cuda_nvcc/linux-x86_64/"
    "cuda_nvcc-linux-x86_64-12.9.86-archive.tar.xz",
    "sha256": "7a1a5b652e5ef85c82b721d10672fc9a2dbaab44e9bd3c65a69517bf53998c35",
}


FETCH_RETRY_AFTER_S = 6 * 3600  # how long a failed nvcc fetch keeps later tasks from retrying


class BuildError(RuntimeError):
    """nvcc or a host compiler is missing, or the compile failed (message says which)."""


@dataclass(frozen=True)
class Nvcc:
    path: Path
    version: str  # e.g. "12.9.86"
    origin: str  # "MODMULT_NVCC" | "PATH" | "CUDA_HOME" | "/usr/local/cuda" | "fetched"


def cache_dir() -> Path:
    env = os.environ.get("MODMULT_CACHE_DIR")
    return Path(env) if env else Path.home() / ".cache" / "lab-modmult"


def nvcc_home() -> Path:
    env = os.environ.get("MODMULT_NVCC_HOME")
    return Path(env) if env else Path.home() / ".cache" / "lab-modmult"


def _log(msg: str) -> None:
    print(f"[modmult] {msg}", file=sys.stderr)


def nvcc_version(path: Path) -> str | None:
    try:
        out = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True, timeout=60
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"V(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def supports_arch(path: Path, cc: str) -> bool:
    try:
        out = subprocess.run(
            [str(path), "--list-gpu-arch"], capture_output=True, text=True, timeout=60
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return f"compute_{cc}" in out.split()


def _candidates() -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    env = os.environ.get("MODMULT_NVCC")
    if env:
        out.append((Path(env), "MODMULT_NVCC"))
    on_path = shutil.which("nvcc")
    if on_path:
        out.append((Path(on_path), "PATH"))
    home = os.environ.get("CUDA_HOME") or os.environ.get("CUDA_PATH")
    if home:
        out.append((Path(home) / "bin" / "nvcc", "CUDA_HOME"))
    out.append((SYSTEM_NVCC, "/usr/local/cuda"))
    fetched = nvcc_home() / f"cuda_nvcc-{NVCC_REDIST['version']}" / "bin" / "nvcc"
    out.append((fetched, "fetched"))
    return out


def fetch_failed_marker() -> Path:
    return nvcc_home() / f"cuda_nvcc-{NVCC_REDIST['version']}.fetch-failed"


def _recent_fetch_failure() -> str | None:
    """Why an earlier fetch on this box failed, if it did within ``FETCH_RETRY_AFTER_S``."""
    marker = fetch_failed_marker()
    try:
        rec = json.loads(marker.read_text())
        age = time.time() - float(rec["t"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not 0 <= age < FETCH_RETRY_AFTER_S:
        return None
    return f"{age / 60:.0f} min ago: {rec.get('reason', '?')}"


def fetch_nvcc() -> Path:
    """Download + verify + unpack NVIDIA's pinned redistributable nvcc; return its bin/nvcc.

    Any failure (network, truncated read, hash, unpack) raises ``BuildError`` and is recorded in
    ``fetch_failed_marker()``, so later tasks on this box skip the download for a while."""
    dest = nvcc_home() / f"cuda_nvcc-{NVCC_REDIST['version']}"
    nvcc = dest / "bin" / "nvcc"
    if nvcc.exists():
        return nvcc
    earlier = _recent_fetch_failure()
    if earlier:
        raise BuildError(f"nvcc fetch failed on this box {earlier}; not retrying "
                         f"(delete {fetch_failed_marker()} to retry)")
    try:
        _download_nvcc(dest, nvcc)
    except Exception as e:  # noqa: BLE001 - every failure is remembered, then reported
        reason = f"{type(e).__name__}: {e}"[:300]
        try:
            fetch_failed_marker().write_text(json.dumps({"t": time.time(), "reason": reason}))
        except OSError:
            pass
        if isinstance(e, BuildError):
            raise
        raise BuildError(f"could not fetch nvcc ({reason})") from e
    fetch_failed_marker().unlink(missing_ok=True)
    return nvcc


def _download_nvcc(dest: Path, nvcc: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / "cuda_nvcc.tar.xz"
        with urllib.request.urlopen(NVCC_REDIST["url"], timeout=120) as resp, \
                archive.open("wb") as f:
            shutil.copyfileobj(resp, f, 1 << 20)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != NVCC_REDIST["sha256"]:
            raise BuildError(f"nvcc archive sha256 mismatch: {digest}")
        unpack = Path(tmp) / "x"
        with tarfile.open(archive) as tf:
            tf.extractall(unpack, filter="tar")
        (top,) = [p for p in unpack.iterdir() if p.is_dir()]
        try:
            os.replace(top, dest)
        except OSError:
            if not nvcc.exists():  # a concurrent fetch may have won the rename
                raise
    _log(f"fetched nvcc {NVCC_REDIST['version']} in {time.monotonic() - t0:.1f}s -> {dest}")


def find_nvcc(cc: str, fetch: bool | None = None) -> Nvcc:
    """The first nvcc that can target ``sm_<cc>``; fetch the pinned one if allowed and needed."""
    if fetch is None:
        fetch = os.environ.get("MODMULT_NVCC_FETCH", "1") != "0"
    tried: list[str] = []
    for path, origin in _candidates():
        if origin == "fetched" and not path.exists():
            if not fetch:
                tried.append("fetch (disabled by MODMULT_NVCC_FETCH=0)")
                continue
            path = fetch_nvcc()
        if not path.exists():
            continue
        version = nvcc_version(path)
        if version and supports_arch(path, cc):
            return Nvcc(path, version, origin)
        tried.append(f"{path} ({version or 'unreadable'}: no compute_{cc})")
    raise BuildError(f"no nvcc that can target sm_{cc}; tried: {'; '.join(tried) or 'nothing'}")


def runtime_include() -> Path | None:
    """cuda_runtime.h / cuda.h from the nvidia-cuda-runtime-cu12 wheel, if installed."""
    try:
        import nvidia.cuda_runtime as rt  # type: ignore[import-not-found]
    except ImportError:
        return None
    for base in getattr(rt, "__path__", []):
        inc = Path(base) / "include"
        if (inc / "cuda_runtime.h").exists():
            return inc
    return None


def source_key(nvcc: Nvcc) -> str:
    h = hashlib.sha256()
    for p in [SOURCE, *sorted(CGBN_DIR.rglob("*"))]:
        if p.is_file():
            h.update(p.relative_to(HERE).as_posix().encode())
            h.update(p.read_bytes())
    h.update(nvcc.version.encode())
    h.update(" ".join(FLAGS).encode())
    return h.hexdigest()[:16]


def compile_args(nvcc: Nvcc, cc: str, out: Path) -> list[str]:
    args = [str(nvcc.path), *FLAGS, f"-arch=sm_{cc}", f"-I{HERE}", "-Xptxas", "-v"]
    own_headers = (nvcc.path.parent.parent / "include" / "cuda_runtime.h").exists()
    inc = runtime_include()
    if not own_headers:
        if inc is None:
            raise BuildError("nvcc has no cuda_runtime.h and nvidia-cuda-runtime-cu12 is missing")
        args.append(f"-I{inc}")
    return [*args, "-o", str(out), str(SOURCE)]


@dataclass(frozen=True)
class Built:
    cubin: Path
    nvcc: Nvcc
    key: str
    compile_s: float  # 0.0 when the cubin came from the cache
    ptxas_log: str


def build(cc: str, fetch: bool | None = None, out_dir: Path | None = None) -> Built:
    """Return the cubin for ``sm_<cc>``, compiling it with nvcc unless it is cached (in
    ``out_dir``, default ``<cache>/cgbn``)."""
    nvcc = find_nvcc(cc, fetch)
    key = source_key(nvcc)
    out = (out_dir or cache_dir() / "cgbn") / f"chain-{key}-sm_{cc}.cubin"
    log_path = out.with_suffix(".log")
    if out.exists() and out.stat().st_size > 0:
        log = log_path.read_text() if log_path.exists() else ""
        return Built(out, nvcc, key, 0.0, log)
    if not (shutil.which("g++") or shutil.which("gcc")):
        raise BuildError("nvcc needs a host compiler (g++/gcc) on PATH, even for -cubin")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".tmp{os.getpid()}.cubin")
    t0 = time.monotonic()
    proc = subprocess.run(
        compile_args(nvcc, cc, tmp), capture_output=True, text=True, timeout=900
    )
    dt = time.monotonic() - t0
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise BuildError(f"nvcc failed for sm_{cc} ({nvcc.path}):\n{proc.stderr[-4000:]}")
    log_path.write_text(proc.stderr)
    os.replace(tmp, out)
    _log(f"built CGBN chain kernels for sm_{cc} with nvcc {nvcc.version} ({nvcc.origin}) "
         f"in {dt:.1f}s -> {out}")
    return Built(out, nvcc, key, dt, proc.stderr)


def ptxas_resources(log: str) -> dict[str, dict[str, int]]:
    """Per entry function: registers and spill bytes, parsed from ``-Xptxas -v`` output."""
    res: dict[str, dict[str, int]] = {}
    fn = None
    for line in log.splitlines():
        m = re.search(r"Compiling entry function '(\w+)'", line)
        if m:
            fn = m.group(1)
            res[fn] = {}
            continue
        if fn is None:
            continue
        m = re.search(r"(\d+) bytes spill stores, (\d+) bytes spill loads", line)
        if m:
            res[fn]["spill_store_bytes"] = int(m.group(1))
            res[fn]["spill_load_bytes"] = int(m.group(2))
        m = re.search(r"Used (\d+) registers", line)
        if m:
            res[fn]["regs"] = int(m.group(1))
    return res
