"""The radar: Air France / KLM premium cabins, all of Europe <-> the world, 12 months ahead.

Three kinds of finds, each deduplicated against the others:
- anomalies: a line's floor far below BOTH its own 12-month median AND the usual price for its
  distance (a log-log fit over every line of that cabin), and under a sane absolute ceiling;
- fresh: cheap seats that were not there at the previous scan (Air France / KLM just opened them);
- promos: a line suddenly priced low on many more dates than at the previous scan.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field

from .config import Config, airports

log = logging.getLogger(__name__)
LETTER = {"premium": "W", "business": "J", "first": "F"}
EUROPE = {"France", "United Kingdom", "Netherlands", "Belgium", "Luxembourg", "Germany", "Switzerland", "Austria",
          "Italy", "Spain", "Portugal", "Ireland", "Denmark", "Norway", "Sweden", "Finland", "Iceland", "Poland",
          "Czech Republic", "Czechia", "Hungary", "Greece", "Croatia", "Slovenia", "Slovakia", "Romania", "Bulgaria",
          "Serbia", "Malta", "Cyprus", "Estonia", "Latvia", "Lithuania", "Albania", "Montenegro",
          "North Macedonia", "Macedonia", "Bosnia and Herzegovina", "Monaco"}


@dataclass
class Row:
    cabin: str
    o: str
    d: str
    oc: str
    dc: str
    date: dt.date
    miles: int
    taxes: float
    seats: int | None
    airlines: list[str]
    direct: bool
    km: float
    region: str = ""             # region of the non-European end

    @property
    def cost(self) -> float:      # miles at 1.1 c€ + taxes
        return self.miles * 0.011 + self.taxes


@dataclass
class Find:
    kind: str                     # anomaly | fresh | promo
    cabin: str
    euro: str                     # European city of the line
    far: str                      # the other end
    out: bool                     # True: Europe -> far
    miles: int
    taxes: float
    dates: list[dt.date]
    seats: int | None
    airlines: list[str]
    direct: bool
    km: float
    median: float = 0
    model: float = 0
    n_days: int = 0
    n_floor: int = 0
    others: list[tuple[str, int, float]] = field(default_factory=list)   # other European cities at ~ same price
    cash: float | None = None
    best_date: dt.date | None = None
    o_ap: str = ""                # airports of the cheapest flight (for links and cash)
    d_ap: str = ""
    region: str = ""
    back: "Find | None" = None    # the other direction of the same line, when it is cheap too

    @property
    def key(self) -> str:
        return f"{self.kind}|{self.cabin}|{self.euro}|{self.far}|{int(self.out)}|{self.miles}"


def europe(code: str) -> bool:
    a = airports().get(code)
    return bool(a) and a[3] in EUROPE


def parse(cfg: Config, rows: list[dict], cabin: str, allowed: set[str], min_km: float,
          max_age_days: int = 10, now: dt.datetime | None = None) -> list[Row]:
    c = LETTER[cabin]
    out = []
    for r in rows:
        if not r.get(f"{c}Available"):
            continue
        if now and r.get("UpdatedAt"):    # not seen by seats.aero for too long: maybe already gone
            try:
                if (now - dt.datetime.fromisoformat(str(r["UpdatedAt"])[:19])).days > max_age_days:
                    continue
            except ValueError:
                pass
        rt = r.get("Route") or {}
        o, d = rt.get("OriginAirport") or r.get("OriginAirport"), rt.get("DestinationAirport") or r.get("DestinationAirport")
        if not o or not d or europe(o) == europe(d):
            continue                       # Europe <-> rest of the world only
        try:
            miles = int(float(r.get(f"{c}MileageCost") or 0))
            date = dt.date.fromisoformat(str(r.get("Date") or r.get("ParsedDate"))[:10])
        except (TypeError, ValueError):
            continue
        airlines = [a.strip() for a in str(r.get(f"{c}Airlines") or "").split(",") if a.strip()]
        if miles <= 0 or not airlines or not set(airlines) <= allowed:
            continue
        km = cfg.distance_km(o, d)
        if not math.isfinite(km) or km < min_km:
            continue
        tx = r.get(f"{c}TotalTaxes")
        taxes = cfg.to_eur(tx / 100, r.get("TaxesCurrency") or "USD") if isinstance(tx, (int, float)) else 0.0
        region = rt.get("DestinationRegion") if europe(o) else rt.get("OriginRegion")
        out.append(Row(cabin, o, d, cfg.city_of(o), cfg.city_of(d), date, miles, round(taxes), r.get(f"{c}RemainingSeats"),
                       airlines, bool(r.get(f"{c}Direct")), km, region or ""))
    return out


def fit(points: list[tuple[float, float]]) -> tuple[float, float] | None:
    pts = [(math.log(k), math.log(v)) for k, v in points if k > 0 and v > 0]
    if len(pts) < 15:
        return None
    mx, my = sum(x for x, _ in pts) / len(pts), sum(y for _, y in pts) / len(pts)
    var = sum((x - mx) ** 2 for x, _ in pts)
    if not var:
        return None
    b = sum((x - mx) * (y - my) for x, y in pts) / var
    return math.exp(my - b * mx), b


def _lines(rows: list[Row]) -> dict[tuple, dict[dt.date, Row]]:
    """(cabin, european city, far city, out) -> {date: cheapest row}"""
    lines: dict[tuple, dict[dt.date, Row]] = defaultdict(dict)
    for r in rows:
        out = europe(r.o)
        key = (r.cabin, r.oc if out else r.dc, r.dc if out else r.oc, out)
        cur = lines[key].get(r.date)
        if cur is None or (r.miles, r.taxes) < (cur.miles, cur.taxes):
            lines[key][r.date] = r
    return lines


def analyse(cfg: Config, rows: list[Row], store, today: dt.date) -> dict[str, list[Find]]:
    rc = cfg.raw.get("radar", {})
    caps = {"premium": 45000, "business": 75000, "first": 120000}
    caps.update({k: int(v) for k, v in rc.get("max_miles", {}).items()})
    route_ratio, model_ratio = float(rc.get("route_ratio", 0.65)), float(rc.get("model_ratio", 0.85))
    min_ahead = today + dt.timedelta(days=int(rc.get("min_days_ahead", 14)))
    lines = {k: {d: r for d, r in v.items() if d >= min_ahead} for k, v in _lines(rows).items()}
    lines = {k: v for k, v in lines.items() if v}

    # usual price for a distance, per cabin (fit on each line's 25th percentile)
    models = {}
    for cabin in {k[0] for k in lines}:
        pts = []
        for k, days in lines.items():
            if k[0] == cabin and len(days) >= 6:
                ms = sorted(r.miles for r in days.values())
                pts.append((next(iter(days.values())).km, ms[len(ms) // 4]))
        models[cabin] = fit(pts)
    log.info("radar: %d lines, models %s", len(lines),
             {c: (round(m[0], 1), round(m[1], 3)) if m else None for c, m in models.items()})

    def make(kind, key, days, picked, median, model):
        cabin, euro, far, out = key
        best = min(picked, key=lambda r: (r.cost, -(r.seats or 0)))
        return Find(kind, cabin, euro, far, out, best.miles, best.taxes, sorted(r.date for r in picked),
                    max((r.seats or 0 for r in picked), default=0) or None, best.airlines, best.direct, best.km,
                    median, model, len(days), len(picked), best_date=best.date,
                    o_ap=best.o, d_ap=best.d, region=best.region)

    # 1. anomalies
    anomalies = []
    for key, days in lines.items():
        first = key[0] == "first"            # few first-class seats: judged on the line itself only
        if len(days) < (4 if first else 8) or (not first and not models.get(key[0])):
            continue
        km = next(iter(days.values())).km
        if models.get(key[0]):
            a, b = models[key[0]]
            model = a * km ** b
        else:
            model = float("inf")
        median = statistics.median(r.miles for r in days.values())
        floor = min(r.miles for r in days.values())
        if floor > caps.get(key[0], 75000) or floor > route_ratio * median or floor > model_ratio * model:
            continue
        picked = [r for r in days.values() if r.miles <= floor * 1.03]
        if len(picked) > 0.3 * len(days):
            continue                       # the line's normal level, not an anomaly
        anomalies.append(make("anomaly", key, days, picked, median, model))

    # 2. fresh seats and 3. promos, against the previous scan
    cheap_now, counts_now = {}, {}
    for key, days in lines.items():
        if len(days) < 6:
            continue
        median = statistics.median(r.miles for r in days.values())
        level = min(0.8 * median, caps.get(key[0], 75000))
        cheap = {d: r for d, r in days.items() if r.miles <= level}
        counts_now["|".join(map(str, key))] = len(cheap)
        for d in cheap:
            cheap_now[f"{'|'.join(map(str, key))}|{d.isoformat()}"] = 1
    prev_cheap = store.get_cache("radar_cheap", max_age_days=4)
    prev_counts = store.get_cache("radar_counts", max_age_days=4)
    store.put_cache("radar_cheap", cheap_now, today)
    store.put_cache("radar_counts", counts_now, today)
    taken = {(f.cabin, f.euro, f.far, f.out) for f in anomalies}
    fresh, promos = [], []
    if prev_cheap is not None and prev_counts is not None:
        for key, days in lines.items():
            k = "|".join(map(str, key))
            if key in taken or k not in prev_counts:
                continue                   # a line seen for the first time is a baseline
            median = statistics.median(r.miles for r in days.values())
            level = min(0.8 * median, caps.get(key[0], 75000))
            new = [r for d, r in days.items() if r.miles <= level and f"{k}|{d.isoformat()}" not in prev_cheap]
            n_now, n_prev = counts_now.get(k, 0), prev_counts.get(k, 0)
            if n_now >= max(4, 2 * n_prev, n_prev + 4) and n_now <= 0.4 * len(days):
                promos.append(make("promo", key, days, [r for r in days.values() if r.miles <= level], median, 0))
                taken.add(key)
            elif new:
                fresh.append(make("fresh", key, days, new, median, 0))
    else:
        log.info("radar: baseline saved, fresh seats and promos start at the next scan")

    # one find per (cabin, far city, direction): the cheapest European city, the others listed
    def collapse(finds):
        groups = defaultdict(list)
        for f in finds:
            groups[(f.cabin, f.far, f.out)].append(f)
        out = []
        for fs in groups.values():
            fs.sort(key=lambda f: f.miles * 0.011 + f.taxes)
            best = fs[0]
            best.others = [(f.euro, f.miles, f.taxes) for f in fs[1:4] if f.miles <= best.miles * 1.1]
            out.append(best)
        return out

    def pair(finds):
        """Outbound and return of the same line become one find (the cheapest direction leads)."""
        by = {(f.cabin, f.euro, f.far, f.out): f for f in finds}
        out, used = [], set()
        for f in sorted(finds, key=lambda f: f.miles / max(f.median, 1)):
            if id(f) in used:
                continue
            other = by.get((f.cabin, f.euro, f.far, not f.out))
            used.add(id(f))
            if other is not None and id(other) not in used:
                used.add(id(other))
                lead, ret = (f, other) if f.out else (other, f)    # always told as Europe -> far, then the way back
                lead.back = ret
                out.append(lead)
            else:
                out.append(f)
        return out

    anomalies = sorted(pair(collapse(anomalies)), key=lambda f: f.miles / min(f.median, f.model))
    for f in anomalies:
        if not math.isfinite(f.model):
            f.model = f.median
    fresh = sorted(collapse(fresh), key=lambda f: f.miles / f.median)
    promos = sorted(collapse(promos), key=lambda f: f.miles / f.median)
    log.info("radar: %d anomalies, %d fresh, %d promos", len(anomalies), len(fresh), len(promos))
    return {"anomaly": anomalies, "fresh": fresh, "promo": promos}
