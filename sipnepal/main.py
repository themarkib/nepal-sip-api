"""SIP Nepal API — live tracker for every SIP (open-ended mutual fund) scheme in Nepal."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
from enum import Enum

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import calc
from .source import BASE_URL, Fetched, ShareSansarSource, UpstreamError


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.source = ShareSansarSource()
    yield
    await app.state.source.aclose()


app = FastAPI(
    title="Nepal SIP API",
    version="1.0.0",
    description=(
        "Tracks every Systematic Investment Plan scheme (open-ended mutual fund) in "
        "Nepal. Data is fetched live from ShareSansar and cached briefly. NAVs are "
        "published by fund managers once per business day, so `nav_date` tells you "
        "how current each figure is."
    ),
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])


@app.exception_handler(UpstreamError)
async def upstream_error(_: Request, exc: UpstreamError):
    return JSONResponse(
        status_code=502,
        content={"detail": f"Could not fetch live data from the source ({exc})."},
    )


class Period(str, Enum):
    daily = "daily"
    weekly = "weekly"
    monthly = "monthly"


class SortKey(str, Enum):
    symbol = "symbol"
    name = "name"
    nav = "nav"
    fund_size = "fund_size"
    nav_date = "nav_date"


class Frequency(str, Enum):
    monthly = "monthly"
    quarterly = "quarterly"


def _meta(*fetched: Fetched) -> dict:
    return {
        "source": BASE_URL,
        "fetched_at": min(f.fetched_at for f in fetched),
        "stale": any(f.stale for f in fetched),
    }


async def _fund(request: Request, symbol: str) -> tuple[dict, Fetched]:
    fetched = await request.app.state.source.funds()
    for fund in fetched.data:
        if fund["symbol"] == symbol.upper():
            return fund, fetched
    raise HTTPException(404, f"No SIP scheme with symbol '{symbol}'. See /sips.")


@app.get("/", include_in_schema=False)
async def root():
    return {"name": app.title, "version": app.version, "docs": "/docs", "sips": "/sips"}


@app.get("/health")
async def health(request: Request):
    """Checks that the upstream source is reachable."""
    fetched = await request.app.state.source.funds()
    return {"status": "degraded" if fetched.stale else "ok", **_meta(fetched)}


@app.get("/sips")
async def list_sips(
    request: Request,
    q: str | None = Query(None, description="Filter by symbol or name"),
    sort: SortKey = SortKey.fund_size,
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """All SIP schemes with their latest NAV and fund size."""
    fetched = await request.app.state.source.funds()
    funds = fetched.data
    if q:
        needle = q.lower()
        funds = [
            f for f in funds
            if needle in f["symbol"].lower() or needle in (f["name"] or "").lower()
        ]
    present = [f for f in funds if f[sort.value] is not None]
    missing = [f for f in funds if f[sort.value] is None]
    present.sort(key=lambda f: f[sort.value], reverse=order == "desc")
    funds = present + missing
    return {
        "count": len(funds),
        "total_fund_size": sum(f["fund_size"] or 0 for f in funds),
        "currency": "NPR",
        "data": funds,
        "meta": _meta(fetched),
    }


@app.get("/sips/{symbol}")
async def get_sip(request: Request, symbol: str):
    """One scheme: latest NAV plus NAV returns over standard windows."""
    fund, fetched = await _fund(request, symbol)
    history = await request.app.state.source.history(fund["source_id"], "daily")
    return {
        "data": {**fund, "returns": calc.returns(history.data)},
        "meta": _meta(fetched, history),
    }


@app.get("/sips/{symbol}/history")
async def get_history(
    request: Request,
    symbol: str,
    period: Period = Period.daily,
    start: date | None = Query(None, description="Inclusive, YYYY-MM-DD"),
    end: date | None = Query(None, description="Inclusive, YYYY-MM-DD"),
):
    """NAV time series. Weekly and monthly points also carry the NEPSE index."""
    fund, fetched = await _fund(request, symbol)
    history = await request.app.state.source.history(fund["source_id"], period.value)
    points = [
        p for p in history.data
        if (start is None or p["date"] >= start) and (end is None or p["date"] <= end)
    ]
    return {
        "symbol": fund["symbol"],
        "name": fund["name"],
        "period": period.value,
        "count": len(points),
        "data": points,
        "meta": _meta(fetched, history),
    }


@app.get("/sips/{symbol}/calculate")
async def calculate_sip(
    request: Request,
    symbol: str,
    amount: float = Query(..., gt=0, description="Instalment amount in NPR"),
    start: date = Query(..., description="First instalment date, YYYY-MM-DD"),
    end: date | None = Query(None, description="Defaults to the latest NAV date"),
    frequency: Frequency = Frequency.monthly,
    include_installments: bool = False,
):
    """Back-test a SIP against the scheme's real NAV history (units, value, XIRR)."""
    fund, fetched = await _fund(request, symbol)
    history = await request.app.state.source.history(fund["source_id"], "daily")
    try:
        result = calc.simulate_sip(
            history.data,
            amount,
            start,
            end,
            interval_months=1 if frequency is Frequency.monthly else 3,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not include_installments:
        result.pop("installments")
    return {
        "symbol": fund["symbol"],
        "name": fund["name"],
        "amount": amount,
        "frequency": frequency.value,
        "currency": "NPR",
        "data": result,
        "meta": _meta(fetched, history),
    }
