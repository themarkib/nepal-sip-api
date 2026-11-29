"""Offline tests: the upstream is replaced by an httpx mock transport."""
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from sipnepal import calc
from sipnepal.main import app
from sipnepal.source import ShareSansarSource

FUNDS = [
    {"companyid": 1, "symbol": "AAA", "companyname": "Alpha SIP", "fund_size": "2000",
     "daily_nav_price": "12.00", "daily_date": "2024-12-31", "weekly_nav_price": "11.9",
     "weekly_date": "2024-12-27", "monthly_nav_price": None, "monthly_date": ""},
    {"companyid": 2, "symbol": "BBB", "companyname": "Beta Yojana", "fund_size": "5000",
     "daily_nav_price": None, "daily_date": "0000-00-00", "weekly_nav_price": None,
     "weekly_date": None, "monthly_nav_price": None, "monthly_date": None},
]
# NAV rises linearly from 10.00 on 2024-01-01 to 12.00 on 2024-12-31
DAYS = 365
HISTORY = [
    {"title": "Daily Nav", "date": str(date(2024, 1, 1) + timedelta(days=i)),
     "value": f"{10 + 2 * i / DAYS:.4f}"}
    for i in range(DAYS + 1)
]


def make_client(fail=None):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if fail and fail():
            return httpx.Response(503)
        if request.url.path.endswith("-chart"):
            return httpx.Response(200, json=HISTORY)
        return httpx.Response(200, json={"recordsTotal": len(FUNDS), "data": FUNDS})

    source = ShareSansarSource(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    client = TestClient(app)
    client.__enter__()
    app.state.source = source
    return client, calls, source


@pytest.fixture
def client():
    c, _, _ = make_client()
    yield c
    c.__exit__(None, None, None)


def test_list_sorted_by_fund_size(client):
    body = client.get("/sips").json()
    assert body["count"] == 2
    assert [f["symbol"] for f in body["data"]] == ["BBB", "AAA"]
    assert body["total_fund_size"] == 7000
    assert body["meta"]["stale"] is False


def test_list_filter_and_null_handling(client):
    body = client.get("/sips", params={"q": "yojana"}).json()
    assert body["count"] == 1
    assert body["data"][0]["nav"] is None and body["data"][0]["nav_date"] is None
    by_nav = client.get("/sips", params={"sort": "nav"}).json()["data"]
    assert [f["symbol"] for f in by_nav] == ["AAA", "BBB"]  # nulls last


def test_detail_returns(client):
    data = client.get("/sips/aaa").json()["data"]
    assert data["nav"] == 12.0
    assert data["returns"]["since_first_nav"]["return_pct"] == 20.0
    assert data["returns"]["3y"] is None  # history does not reach that far
    assert client.get("/sips/nope").status_code == 404


def test_history_range(client):
    body = client.get(
        "/sips/AAA/history", params={"start": "2024-03-01", "end": "2024-03-10"}
    ).json()
    assert body["count"] == 10
    assert body["data"][0]["date"] == "2024-03-01"


def test_calculate(client):
    body = client.get(
        "/sips/AAA/calculate",
        params={"amount": 1000, "start": "2024-01-01", "include_installments": True},
    ).json()["data"]
    assert body["installments_count"] == 12
    assert body["total_invested"] == 12000
    assert body["current_value"] > 12000
    assert body["xirr_pct"] > body["absolute_return_pct"]  # money was invested gradually
    assert body["installments"][0]["nav"] == 10.0
    assert client.get(
        "/sips/AAA/calculate", params={"amount": 1000, "start": "2030-01-01"}
    ).status_code == 422


def test_cache_and_stale_fallback(monkeypatch):
    down = {"v": False}
    client, calls, source = make_client(fail=lambda: down["v"])
    try:
        client.get("/sips")
        client.get("/sips")
        assert calls["n"] == 1  # second call served from cache
        down["v"] = True
        monkeypatch.setattr("sipnepal.source.LIST_TTL", 0)
        body = client.get("/sips").json()
        assert body["count"] == 2 and body["meta"]["stale"] is True
        source._cache.clear()
        assert client.get("/sips").status_code == 502
    finally:
        client.__exit__(None, None, None)


def test_xirr_known_value():
    rate = calc.xirr([(date(2023, 1, 1), -1000), (date(2024, 1, 1), 1100)])
    assert rate == pytest.approx(0.10, abs=1e-6)
