"""Experiment-side contract helpers (spec §7) — the config-consumption handshake.

The lab passes sweep overrides to entrypoints as loose ``key=value`` argv tokens. Historically
entrypoints parsed those ad hoc and silently ignored unknown keys — a typo or stale script could
run a *different experiment than requested* while reporting success (field-report #1). The
handshake that closes this loop: the entrypoint writes ``$LAB_RUN_DIR/effective_config.json``
with the config it actually consumed, and the store compares it against the submitted config at
the succeeded transition, failing the job on unconsumed keys (see ``JobStore.update_manifest``).

Adopting the convention is one call::

    from lab.experiment import get_overrides
    ov = get_overrides(known={"steps", "seeds"})       # parses sys.argv, writes the file,
    steps = int(ov.get("steps", "100"))                # and exits non-zero on unknown keys

Entrypoints that avoid importing ``lab`` may simply write the JSON file themselves — the store
only looks at the file (same zero-coupling stance as ``metrics.log_metric``).

Surviving a pause (the OpenShift backend's window close) is three more calls: check
:func:`stop_requested` at safe points, save into :func:`checkpoint_dir` and :func:`exit_paused`;
on start, load from there when :func:`is_resume`. Outside OpenShift nothing ever asks to stop and
the checkpoint directory is ``$LAB_RUN_DIR/checkpoint``, so the same entrypoint runs anywhere.

This module deliberately imports nothing from ``lab.store``/``lab.core``.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

EFFECTIVE_CONFIG_FILE = "effective_config.json"

# The exit status that means "I saved a checkpoint and stopped; resume me later". The OpenShift
# pod wrapper keeps its own copy of this literal (it imports only the standard library).
PAUSED_EXIT_CODE = 75


def parse_overrides(argv: Sequence[str]) -> dict[str, str]:
    """Parse loose ``key=value`` tokens (the lab's sweep-override convention). Tokens without
    ``=`` are ignored — matching the ad-hoc parsers this replaces. Pure."""
    out: dict[str, str] = {}
    for token in argv:
        if "=" not in token or token.startswith("-"):
            continue
        key, _, value = token.partition("=")
        out[key] = value
    return out


def _resolve_run_dir(run_dir: str | Path | None) -> Path:
    if run_dir is not None:
        return Path(run_dir)
    return Path(os.environ.get("LAB_RUN_DIR", "."))


def write_effective_config(config: Mapping[str, Any], run_dir: str | Path | None = None) -> Path:
    """Write the config the entrypoint actually consumed to ``$LAB_RUN_DIR`` (or ``run_dir``)."""
    path = _resolve_run_dir(run_dir) / EFFECTIVE_CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(config), indent=2, sort_keys=True, default=str))
    return path


def read_effective_config(run_dir: str | Path) -> dict[str, Any] | None:
    """The entrypoint's reported config, ``None`` if never reported. Raises :class:`ValueError`
    on corrupt/non-dict JSON — corrupt evidence must not pass as absent."""
    path = Path(run_dir) / EFFECTIVE_CONFIG_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise ValueError(f"{EFFECTIVE_CONFIG_FILE} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{EFFECTIVE_CONFIG_FILE} must contain a JSON object")
    return data


def get_overrides(
    known: Iterable[str] | None = None,
    *,
    argv: Sequence[str] | None = None,
    run_dir: str | Path | None = None,
) -> dict[str, str]:
    """Parse overrides, write ``effective_config.json``, and (with a ``known`` schema) refuse
    unknown keys by exiting non-zero — failing at runtime instead of post-hoc.

    The effective file is written *before* the unknown-key check so the lab can still diagnose
    what was consumed even when the job dies here.
    """
    overrides = parse_overrides(sys.argv[1:] if argv is None else argv)
    write_effective_config(overrides, run_dir=run_dir)
    if known is not None:
        unknown = sorted(set(overrides) - set(known))
        if unknown:
            raise SystemExit(
                f"unknown config override(s): {unknown} — known keys: {sorted(set(known))}"
            )
    return overrides


def unreferenced_keys(source: str, keys: Iterable[str]) -> list[str]:
    """Keys whose literal string never appears in ``source`` — the cheap pre-submit lint for
    legacy entrypoints that don't write ``effective_config.json``. Heuristic by design."""
    return sorted(k for k in keys if k not in source)


def checkpoint_dir() -> Path:
    """The directory that survives a pause: ``$LAB_CHECKPOINT_DIR`` (set by the OpenShift pod
    wrapper, on the shared volume), else ``$LAB_RUN_DIR/checkpoint``. Created if missing."""
    raw = os.environ.get("LAB_CHECKPOINT_DIR")
    path = Path(raw) if raw else _resolve_run_dir(None) / "checkpoint"
    path.mkdir(parents=True, exist_ok=True)
    return path


def stop_requested() -> bool:
    """True once the lab has asked this run to stop (the window is closing, or the job was
    cancelled): ``$LAB_STOP_FILE`` is set and the file exists. Check it at safe points; it is
    always False outside OpenShift. Cheap enough to call every step (one ``stat``)."""
    raw = os.environ.get("LAB_STOP_FILE")
    return raw is not None and raw != "" and Path(raw).exists()


def is_resume() -> bool:
    """True when this run continues an earlier one that left a checkpoint (``LAB_RESUME=1``)."""
    return os.environ.get("LAB_RESUME") == "1"


def exit_paused() -> NoReturn:
    """Exit with :data:`PAUSED_EXIT_CODE` after saving into :func:`checkpoint_dir` — the segment
    is then recorded as paused with a save, and the job resumes at the next window."""
    sys.exit(PAUSED_EXIT_CODE)
