"""In-memory Vast account for fleet tests. Records every call; never touches the network."""

from __future__ import annotations

import re
from typing import Any


class FakeVastError(Exception):
    def __init__(self, msg: str, status_code: int | None = None) -> None:
        super().__init__(msg)
        self.response = type("R", (), {"status_code": status_code})() if status_code else None


class FakeVast:
    def __init__(
        self,
        offers: list[Any] | None = None,
        instances: list[dict[str, Any]] | None = None,
        *,
        page_size: int = 2,
        honor_search: bool = False,
        bid_offers: list[Any] | None = None,
    ) -> None:
        self.offers: list[Any] = list(offers or [])
        # what an interruptible search (``type="bid"``) returns; on-demand searches get ``offers``
        self.bid_offers: list[Any] = list(bid_offers or [])
        # search_offers like Vast's: a ``dph_total>=X`` part of the query filters, ``order``
        # sorts and ``limit`` caps (off: every offer, as the older tests expect)
        self.honor_search = honor_search
        self.instances: list[dict[str, Any]] = list(instances or [])
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.page_size = page_size
        self.next_id = 9000
        # switches
        self.raise_on: dict[str, Exception] = {}
        self.return_on: dict[str, Any] = {}

    def _rec(self, name: str, **kw: Any) -> Any:
        self.calls.append((name, kw))
        if name in self.raise_on:
            raise self.raise_on[name]
        if name in self.return_on:
            return self.return_on[name]
        return None

    def search_offers(self, **kw: Any) -> list[Any]:
        r = self._rec("search_offers", **kw)
        if r is not None:
            return r  # type: ignore[no-any-return]
        pool = self.bid_offers if kw.get("type") == "bid" else self.offers
        if not self.honor_search:
            return list(pool)
        rows = [o for o in pool if isinstance(o, dict)]
        for part in str(kw.get("query", "")).split():
            m = re.fullmatch(r"dph_total>=([0-9.]+)", part)
            if m:
                rows = [o for o in rows if float(o.get("dph_total") or 0) >= float(m.group(1))]
        if kw.get("order") == "dph_total":
            rows.sort(key=lambda o: (float(o.get("dph_total") or 0), o.get("id")))
        limit = kw.get("limit")
        return rows[:limit] if isinstance(limit, int) else rows

    def create_instance(self, **kw: Any) -> dict[str, Any]:
        r = self._rec("create_instance", **kw)
        if r is not None:
            return r  # type: ignore[no-any-return]
        self.next_id += 1
        self.instances.append({"id": self.next_id, "label": kw.get("label")})
        return {"success": True, "new_contract": self.next_id, "instance_api_key": "k" * 64}

    def destroy_instance(self, **kw: Any) -> dict[str, Any]:
        r = self._rec("destroy_instance", **kw)
        if r is not None:
            return r  # type: ignore[no-any-return]
        before = len(self.instances)
        self.instances = [i for i in self.instances if i["id"] != kw["id"]]
        if len(self.instances) == before:
            raise FakeVastError("no_such_instance", 404)
        return {"success": True}

    def show_instances(self) -> list[dict[str, Any]]:
        r = self._rec("show_instances")
        return list(self.instances) if r is None else r  # type: ignore[no-any-return]

    def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
        r = self._rec("show_instances_v1", params=params)
        if r is not None:
            return r  # type: ignore[no-any-return]
        # Vast's v1 listing pages with ``after_token`` (vastai-sdk's own CLI sends it); like the
        # real API, any other parameter name is ignored and page one comes back again.
        start = int(params.get("after_token") or 0)
        chunk = self.instances[start : start + self.page_size]
        end = start + self.page_size
        return {"instances": chunk, "next_token": str(end) if end < len(self.instances) else None}


class FakeVastLegacy(FakeVast):
    """An SDK without ``show_instances_v1``: ``hasattr`` is False, only ``show_instances`` works."""

    @property  # type: ignore[override]
    def show_instances_v1(self) -> Any:
        raise AttributeError("show_instances_v1")
