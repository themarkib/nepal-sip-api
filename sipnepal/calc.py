"""Pure calculations over a NAV history (list of {"date", "nav"}, sorted by date)."""
from __future__ import annotations

import calendar
from bisect import bisect_left, bisect_right
from datetime import date, timedelta

RETURN_WINDOWS = {
    "1w": 7,
    "1m": 30,
    "3m": 91,
    "6m": 182,
    "1y": 365,
    "3y": 365 * 3,
    "5y": 365 * 5,
}


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def returns(history: list[dict]) -> dict:
    """Point-to-point NAV change per window; annualised (CAGR) beyond one year.

    NAV-only: dividends paid out by a scheme lower its NAV and are not added back.
    """
    if not history:
        return {}
    dates = [p["date"] for p in history]
    last = history[-1]
    out: dict[str, dict | None] = {}

    def entry(start: dict) -> dict:
        days = (last["date"] - start["date"]).days
        change = last["nav"] / start["nav"] - 1
        item = {
            "from_date": start["date"],
            "from_nav": start["nav"],
            "return_pct": round(change * 100, 2),
        }
        if days > 365:
            item["annualized_pct"] = round(((1 + change) ** (365 / days) - 1) * 100, 2)
        return item

    for label, days in RETURN_WINDOWS.items():
        target = last["date"] - timedelta(days=days)
        i = bisect_right(dates, target) - 1  # latest NAV on or before the target
        # Skip windows the history does not cover (or covers only with a big gap).
        if i < 0 or (target - dates[i]).days > max(10, days * 0.1):
            out[label] = None
        else:
            out[label] = entry(history[i])
    out["since_first_nav"] = entry(history[0]) if len(history) > 1 else None
    return out


def xirr(cashflows: list[tuple[date, float]]) -> float | None:
    """Annualised money-weighted return, by bisection. None if it cannot be bracketed."""
    if len(cashflows) < 2:
        return None
    t0 = cashflows[0][0]
    flows = [((d - t0).days / 365, amt) for d, amt in cashflows]

    def npv(rate: float) -> float:
        return sum(amt / (1 + rate) ** t for t, amt in flows)

    lo, hi = -0.9999, 100.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
        if hi - lo < 1e-9:
            break
    return (lo + hi) / 2


def simulate_sip(
    history: list[dict],
    amount: float,
    start: date,
    end: date | None = None,
    interval_months: int = 1,
) -> dict:
    """Back-test a SIP: buy `amount` worth of units every `interval_months`.

    Each instalment is executed at the first published NAV on or after its due date.
    """
    if not history:
        raise ValueError("no NAV history available")
    dates = [p["date"] for p in history]
    last = history[-1]
    end = min(end or last["date"], last["date"])
    start = max(start, dates[0])
    if start > end:
        raise ValueError("start date is after the last available NAV")

    installments = []
    units = 0.0
    n = 0
    while (due := _add_months(start, n * interval_months)) <= end:
        i = bisect_left(dates, due)
        if i >= len(dates) or dates[i] > end:
            break
        point = history[i]
        bought = amount / point["nav"]
        units += bought
        installments.append(
            {
                "due_date": due,
                "nav_date": point["date"],
                "nav": point["nav"],
                "units": round(bought, 4),
            }
        )
        n += 1

    if not installments:
        raise ValueError("no instalments fall inside the available NAV history")

    valuation = history[bisect_right(dates, end) - 1]
    invested = amount * len(installments)
    value = units * valuation["nav"]
    flows = [(i["nav_date"], -amount) for i in installments]
    flows.append((valuation["date"], value))
    rate = xirr(flows) if valuation["date"] > installments[0]["nav_date"] else None
    return {
        "first_installment_date": installments[0]["nav_date"],
        "last_installment_date": installments[-1]["nav_date"],
        "installments_count": len(installments),
        "total_invested": round(invested, 2),
        "units_held": round(units, 4),
        "average_cost_per_unit": round(invested / units, 4),
        "valuation_date": valuation["date"],
        "valuation_nav": valuation["nav"],
        "current_value": round(value, 2),
        "gain": round(value - invested, 2),
        "absolute_return_pct": round((value / invested - 1) * 100, 2),
        "xirr_pct": round(rate * 100, 2) if rate is not None else None,
        "installments": installments,
    }
