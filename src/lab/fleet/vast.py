"""Direct Vast.ai offer source for the fleet: search, rent, destroy and list *our* rentals.

The SDK client is built lazily (``lab.backends.skypilot._get_vast_client``) so importing this
module never needs ``vastai-sdk``. Three rules shape it:

* **Ownership is an anchored regex on the whole label** (``run_label_re``). The account is shared
  with other experiments; a substring test is how a reconcile once destroyed someone else's jobs.
* **Secrets never leave this module.** ``create_instance`` returns ``instance_api_key``; it is
  never logged, put in an error string or returned. SDK errors carry ``?api_key=`` URLs, so every
  error text passes through ``lab.redact`` and has query strings stripped. Instance rows are
  projected onto a whitelist (raw rows carry ``onstart`` and ``extra_env``).
* **Politeness:** at least ``min_interval_s`` (monotonic) between any two SDK calls.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from lab.backends.skypilot import cluster_name_for
from lab.placement import DeadHostMemo, machine_key
from lab.redact import redact

_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_MAX_PAGES = 200

# Fields of an instance row we keep. Never ``onstart``/``extra_env``/``jupyter_token``.
INSTANCE_FIELDS = (
    "id",
    "label",
    "actual_status",
    "cur_state",
    "intended_status",
    "status_msg",
    "dph_total",
    "start_date",
    "machine_id",
    "gpu_name",
    "num_gpus",
    "image_uuid",
)


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


@dataclass(frozen=True)
class Offer:
    offer_id: int
    machine_id: int
    gpu_name: str
    num_gpus: int
    dph_total: float
    reliability: float
    cpu_cores: float | None
    compute_cap: int | None
    cuda_max_good: float | None
    disk_gb: float | None
    inet_down_cost_per_gb: float | None
    geolocation: str | None
    dlperf: float | None

    @classmethod
    def from_vast(cls, d: Any) -> Offer | None:
        """Parse one ``search_offers`` row; anything malformed is ``None``, never an exception."""
        if not isinstance(d, dict):
            return None
        try:
            offer_id = int(d["id"])
            machine_id = int(d["machine_id"])
            gpu_name = d["gpu_name"]
            num_gpus = int(d.get("num_gpus", 1))
        except (KeyError, TypeError, ValueError):
            return None
        dph = _num(d.get("dph_total"))
        rel = _num(d.get("reliability", d.get("reliability2")))
        if not isinstance(gpu_name, str) or not gpu_name or dph is None or dph <= 0 or rel is None:
            return None
        cc = _num(d.get("compute_cap"))
        geo = d.get("geolocation")
        return cls(
            offer_id=offer_id,
            machine_id=machine_id,
            gpu_name=gpu_name,
            num_gpus=num_gpus,
            dph_total=dph,
            reliability=rel,
            cpu_cores=_num(d.get("cpu_cores_effective", d.get("cpu_cores"))),
            compute_cap=int(cc) if cc is not None else None,
            cuda_max_good=_num(d.get("cuda_max_good")),
            disk_gb=_num(d.get("disk_space")),
            inet_down_cost_per_gb=_num(d.get("inet_down_cost")),
            geolocation=geo if isinstance(geo, str) else None,
            dlperf=_num(d.get("dlperf")),
        )


@dataclass(frozen=True)
class RentResult:
    instance_id: int | None
    error: str | None


def fleet_label(run_id: str, index: int, *, project: str | None = None) -> str:
    """``<cluster name>-mNN`` — the label every rental of a run carries."""
    return f"{cluster_name_for(run_id, project=project)}-m{index:02d}"


def run_label_re(run_id: str, project: str | None) -> re.Pattern[str]:
    """Anchored full-label pattern for one run's rentals (and nothing else on the account)."""
    return re.compile(rf"^{re.escape(cluster_name_for(run_id, project=project))}-m\d{{2,}}\Z")


def _norm_gpu(name: str) -> str:
    return re.sub(r"[\s_]+", "_", name.strip().lower())


def _safe_text(text: object) -> str:
    return _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(text)))[:500]


class VastFleet:
    def __init__(
        self,
        client: Any | None = None,
        *,
        min_interval_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            from lab.backends import skypilot

            self._client = skypilot._get_vast_client()
        return self._client

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        client = self._get_client()
        if self._last is not None:
            wait = self._last + self._min_interval_s - self._clock()
            if wait > 0:
                self._sleep(wait)
        try:
            return getattr(client, method)(*args, **kwargs)
        finally:
            self._last = self._clock()

    # -- search -------------------------------------------------------------------------------
    def search(
        self,
        *,
        gpu_names: list[str] | None,
        disk_gb: int,
        min_reliability: float = 0.95,
        max_inet_cost_per_gb: float = 0.02,
        limit: int = 300,
        dead: DeadHostMemo | None = None,
        min_cuda: float | None = None,
    ) -> list[Offer]:
        """Rentable single-node offers, cheapest first. Filters are applied locally as well as in
        the query, so a feed that ignores part of the query cannot widen the result."""
        parts = [
            "num_gpus=1",
            f"reliability>={min_reliability}",
            "rentable=true",
            "rented=false",
            f"disk_space>={disk_gb}",
            f"inet_down_cost<={max_inet_cost_per_gb}",
        ]
        if min_cuda is not None:
            parts.append(f"cuda_vers>={min_cuda}")
        if gpu_names:
            parts.append("gpu_name in [" + ",".join(n.strip().replace(" ", "_") for n in gpu_names) + "]")
        raw = self._call(
            "search_offers", query=" ".join(parts), order="dph_total", limit=limit, storage=disk_gb
        )
        struck = dead.dead_keys("vast", kind="machine") if dead is not None else set()
        wanted = {_norm_gpu(n) for n in gpu_names} if gpu_names else None
        out: list[Offer] = []
        for row in raw if isinstance(raw, list) else []:
            o = Offer.from_vast(row)
            if o is None or o.num_gpus != 1 or o.reliability < min_reliability:
                continue
            if wanted is not None and _norm_gpu(o.gpu_name) not in wanted:
                continue
            if o.disk_gb is not None and o.disk_gb < disk_gb:
                continue
            if o.inet_down_cost_per_gb is not None and o.inet_down_cost_per_gb > max_inet_cost_per_gb:
                continue
            if min_cuda is not None and (o.cuda_max_good is None or o.cuda_max_good < min_cuda):
                continue
            if machine_key("vast", o.machine_id) in struck:
                continue
            out.append(o)
        out.sort(key=lambda o: o.dph_total)
        return out

    # -- rent / destroy -----------------------------------------------------------------------
    def rent(
        self,
        offer: Offer,
        *,
        label: str,
        image: str,
        disk_gb: int,
        onstart: str,
        env: dict[str, str],
    ) -> RentResult:
        try:
            resp = self._call(
                "create_instance",
                id=offer.offer_id,
                image=image,
                disk=disk_gb,
                label=label,
                onstart_cmd=onstart,
                env=env,
                runtype="ssh",
                cancel_unavail=True,
            )
        except Exception as e:  # noqa: BLE001 — any SDK/HTTP failure is a failed rent
            return RentResult(None, _safe_text(e))
        if not isinstance(resp, dict):
            return RentResult(None, "create_instance returned an unreadable response")
        if resp.get("success") is not True:
            # Only the error fields: the whole dict may carry instance_api_key.
            detail = resp.get("msg") or resp.get("error") or "create_instance did not succeed"
            return RentResult(None, _safe_text(detail))
        try:
            return RentResult(int(resp["new_contract"]), None)
        except (KeyError, TypeError, ValueError):
            return RentResult(None, "create_instance succeeded but returned no instance id")

    def destroy(self, instance_id: int) -> Literal["confirmed", "failed", "unknown"]:
        """Destroy-call verdict. ``confirmed`` means the call said so (or the instance was already
        gone); the caller still re-checks the listing before trusting it."""
        try:
            resp = self._call("destroy_instance", id=instance_id)
        except Exception as e:  # noqa: BLE001
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404 or "no_such_instance" in str(e):
                return "confirmed"
            return "unknown"
        if isinstance(resp, dict):
            if resp.get("success") is True:
                return "confirmed"
            if resp.get("error") == "no_such_instance":
                return "confirmed"
            return "failed"
        return "unknown"

    # -- listing ------------------------------------------------------------------------------
    def _all_instances(self) -> list[dict[str, Any]]:
        client = self._get_client()
        rows: list[Any] = []
        if hasattr(client, "show_instances_v1"):
            token: str | None = None
            seen: set[str] = set()
            for _ in range(_MAX_PAGES):
                params: dict[str, Any] = {
                    "order_by": json.dumps([{"col": "id", "dir": "asc"}]),
                    "limit": 25,
                }
                if token:
                    params["next_token"] = token
                page = self._call("show_instances_v1", params)
                if isinstance(page, dict):
                    rows.extend(page.get("instances") or [])
                    nxt = page.get("next_token")
                else:
                    rows.extend(page or [])
                    nxt = None
                if not nxt or str(nxt) in seen:
                    break
                seen.add(str(nxt))
                token = str(nxt)
        else:
            page = self._call("show_instances")
            rows = list(page or [])
        return [r for r in rows if isinstance(r, dict)]

    def instances_for_run(self, run_id: str, project: str) -> list[dict[str, Any]]:
        pat = run_label_re(run_id, project)
        out: list[dict[str, Any]] = []
        for r in self._all_instances():
            label = r.get("label")
            if isinstance(label, str) and pat.fullmatch(label):
                out.append({k: r[k] for k in INSTANCE_FIELDS if k in r})
        return out

    @staticmethod
    def billed_dph(instance: dict[str, Any]) -> float | None:
        v = _num(instance.get("dph_total"))
        return v if v is not None and v >= 0 else None
