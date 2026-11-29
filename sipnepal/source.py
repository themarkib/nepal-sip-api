"""Live data source: ShareSansar's open-ended mutual fund feed.

In Nepal, SIPs are offered through open-ended mutual fund schemes, so the
"open-ended" tab of https://www.sharesansar.com/mutual-fund-navs is the
universe of SIP schemes. Both endpoints used here return JSON.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable

import httpx

BASE_URL = "https://www.sharesansar.com"
LIST_URL = f"{BASE_URL}/mutual-fund-navs"
HISTORY_URL = f"{BASE_URL}/mutual-fund-navs-chart"
OPEN_ENDED = 2  # ShareSansar's "type" for open-ended schemes
PAGE_SIZE = 50  # larger page sizes are rejected with an empty result

LIST_TTL = float(os.getenv("SIP_LIST_TTL", "60"))
HISTORY_TTL = float(os.getenv("SIP_HISTORY_TTL", "900"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Referer": LIST_URL,
}


class UpstreamError(Exception):
    """The upstream source failed and no cached copy is available."""


@dataclass
class Fetched:
    data: Any
    fetched_at: datetime
    stale: bool = False  # True when upstream failed and an expired copy was served


def _num(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def normalize_fund(row: dict) -> dict:
    return {
        "symbol": str(row.get("symbol") or "").upper(),
        "name": row.get("companyname"),
        "source_id": row.get("companyid"),
        "fund_size": _num(row.get("fund_size")),
        "nav": _num(row.get("daily_nav_price")),
        "nav_date": _date(row.get("daily_date")),
        "weekly_nav": _num(row.get("weekly_nav_price")),
        "weekly_nav_date": _date(row.get("weekly_date")),
        "monthly_nav": _num(row.get("monthly_nav_price")),
        "monthly_nav_period": row.get("monthly_date") or None,  # Bikram Sambat month
    }


def normalize_history(rows: list[dict]) -> list[dict]:
    points = []
    for row in rows:
        d, nav = _date(row.get("date")), _num(row.get("value"))
        if d is None or nav is None or nav <= 0:
            continue
        point = {"date": d, "nav": nav}
        if "nepseIndex" in row:
            point["nepse_index"] = _num(row["nepseIndex"])
        points.append(point)
    points.sort(key=lambda p: p["date"])
    return points


class ShareSansarSource:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self._client = client or httpx.AsyncClient(
            headers=HEADERS, timeout=20, follow_redirects=True
        )
        self._cache: dict[str, tuple[float, Fetched]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _cached(
        self, key: str, ttl: float, fetch: Callable[[], Awaitable[Any]]
    ) -> Fetched:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        # One upstream request per key at a time; concurrent callers wait and reuse it.
        async with self._locks.setdefault(key, asyncio.Lock()):
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            try:
                data = await fetch()
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                if hit:  # upstream is down: serve the last good copy, flagged
                    return Fetched(hit[1].data, hit[1].fetched_at, stale=True)
                raise UpstreamError(f"{type(exc).__name__}: {exc}") from exc
            fetched = Fetched(data, datetime.now(timezone.utc))
            self._cache[key] = (time.monotonic(), fetched)
            return fetched

    async def _get_json(self, url: str, params: dict) -> Any:
        resp = await self._client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    async def _fetch_funds(self) -> list[dict]:
        rows: list[dict] = []
        while True:
            page = await self._get_json(
                LIST_URL,
                {"draw": 1, "start": len(rows), "length": PAGE_SIZE, "type": OPEN_ENDED},
            )
            batch = page["data"]
            rows.extend(batch)
            if not batch or len(rows) >= int(page.get("recordsTotal") or 0):
                break
        if not rows:
            raise ValueError("upstream returned no funds")
        return [normalize_fund(r) for r in rows]

    async def funds(self) -> Fetched:
        return await self._cached("funds", LIST_TTL, self._fetch_funds)

    async def history(self, source_id: int, period: str = "daily") -> Fetched:
        async def fetch() -> list[dict]:
            rows = await self._get_json(
                HISTORY_URL, {"id": source_id, "criteria": period.upper()}
            )
            if not isinstance(rows, list):
                raise ValueError("unexpected history payload")
            return normalize_history(rows)

        return await self._cached(f"history:{source_id}:{period}", HISTORY_TTL, fetch)
