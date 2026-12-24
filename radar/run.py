"""Daily radar: one bulk pass over Flying Blue premium cabins, Europe <-> the world, 12 months ahead."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os

from . import analysis, emailer, partner
from .cash import Cash
from .config import ROOT, Config
from .names import n
from .store import Store

log = logging.getLogger("radar")
OTHER_REGIONS = ["North America", "South America", "Asia", "Africa", "Oceania"]
LAST = ROOT / "state" / "last_email.json"


def fetch(cfg: Config, today: dt.date) -> list[analysis.Row]:
    rc = cfg.raw.get("radar", {})
    ps = partner.PartnerSeats(cfg, max_calls=int(rc.get("max_calls", 260)))
    start, end = today + dt.timedelta(days=1), today + dt.timedelta(days=int(rc.get("days_ahead", 360)))
    allowed = set(rc.get("airlines", ["AF", "KL"]))
    first_allowed = set(rc.get("first_airlines", ["AF", "KL"]))      # La Première: all of SkyTeam
    rows: list[analysis.Row] = []
    for cabin in rc.get("cabins", ["business", "premium", "first"]):
        for region in OTHER_REGIONS:
            for o, d in (("Europe", region), (region, "Europe")):
                raw = ps.bulk(cabin, start, end, o, d, max_pages=int(rc.get("max_pages", 25)))
                if raw is None:
                    log.warning("bulk %s %s -> %s refused or budget reached", cabin, o, d)
                    continue
                got = analysis.parse(cfg, raw, cabin, first_allowed if cabin == "first" else allowed, float(rc.get("min_km", 1500)),
                                     int(rc.get("max_age_days", 10)), dt.datetime.utcnow())
                last = max((str(r.get("Date"))[:10] for r in raw), default="-")
                log.info("bulk %-8s %-13s -> %-13s %3d calls so far, %5d rows up to %s, %5d Air France / KLM",
                         cabin, o, d, ps.calls, len(raw), last, len(got))
                rows += got
    log.info("seats.aero Pro: %d calls, %d usable rows", ps.calls, len(rows))
    return rows


def pick(cfg: Config, store: Store, finds: dict, now: dt.datetime) -> dict:
    rc = cfg.raw.get("radar", {})
    limits = {"anomaly": int(rc.get("max_anomalies", 8)), "promo": int(rc.get("max_promos", 4)),
              "fresh": int(rc.get("max_fresh", 5))}
    out = {}
    per_zone = int(rc.get("max_per_zone", 3))
    for kind, items in finds.items():
        keep, zones = [], {}
        for f in items:
            if len(keep) >= limits[kind]:
                break
            z = (f.cabin, f.region)
            if zones.get(z, 0) >= per_zone:
                continue                  # variety: not five US business fares in a row
            zones[z] = zones.get(z, 0) + 1
            key = f"{f.cabin}|{f.euro}|{f.far}|{int(f.out)}"      # same line: no repeat for a week unless cheaper
            if store.should_alert(key, f.miles, 8, int(rc.get("resend_days", 7)), now):
                keep.append(f)
        out[kind] = keep
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="radar")
    ap.add_argument("--probe", action="store_true", help="test the seats.aero bulk endpoint")
    ap.add_argument("--test-email", action="store_true", help="re-send the last e-mail")
    ap.add_argument("--dry-run", action="store_true", help="no e-mail, no state change")
    ap.add_argument("--once-a-day", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config()
    if a.probe:
        return partner.probe(cfg)
    if a.test_email:
        if not LAST.exists():
            print("Pas encore d'e-mail à renvoyer.")
            return 1
        m = json.loads(LAST.read_text())
        return 0 if emailer.send("[test] " + m["subject"], m["html"], m["text"]) else 1
    if not partner.available():
        log.error("SEATS_AERO_API_KEY absent")
        return 1
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    today = now.date()
    store = Store(ROOT / "state" / "history.sqlite")
    if a.once_a_day and store.get_cache("radar_ran", max_age_days=0) == today.isoformat():
        log.info("Already ran today")
        return 0

    rows = fetch(cfg, today)
    if not rows:
        log.error("no data from seats.aero")
        return 1
    finds = analysis.analyse(cfg, rows, store, today)
    chosen = pick(cfg, store, finds, now)

    # value the anomalies against the cash fare of the same flight
    cash, rc = Cash(), cfg.raw.get("radar", {})
    for f in chosen["anomaly"][: int(rc.get("cash_checks", 6))]:
        f.cash = cash.one_way(f.o_ap, f.d_ap, f.best_date or f.dates[0], f.cabin)
    log.info("cash check: %d Kiwi calls", cash.calls)

    week = store.get_cache("radar_week", max_age_days=8) or []
    week += [{"way": emailer.way(cfg, f), "cabin": emailer.CABIN[f.cabin], "miles": f.miles, "taxes": f.taxes,
              "when": f"{f.dates[0]:%d/%m/%y}", "score": f.miles / max(f.median, 1)}
             for f in chosen["anomaly"] + chosen["promo"]]
    weekly = None
    if now.weekday() == 6 and week:
        weekly = sorted(week, key=lambda w: w["score"])[:6]

    total = sum(len(v) for v in chosen.values())
    if not total and not weekly:
        log.info("Nothing worth an e-mail today")
    else:
        mile_cents = round(100 * float(cfg.raw.get("general", {}).get("mile_value_eur", 0.011)), 2)
        html, text = emailer.render(cfg, chosen, now, mile_cents, weekly)
        top = (chosen["anomaly"] or chosen["promo"] or chosen["fresh"] or [None])[0]
        subject = (f"Radar premium · {emailer.way(cfg, top)} {emailer.CABIN[top.cabin].lower()} {n(top.miles)} miles"
                   + (f" (+{total - 1})" if total > 1 else "")) if top else "Radar premium · le meilleur de la semaine"
        if a.dry_run:
            print(subject)
            print(text)
            return 0
        LAST.write_text(json.dumps({"subject": subject, "html": html, "text": text}, ensure_ascii=False))
        if emailer.send(subject, html, text):
            for fs in chosen.values():
                for f in fs:
                    store.mark_alerted(f"{f.cabin}|{f.euro}|{f.far}|{int(f.out)}", f.miles, now)
                    if f.back:
                        store.mark_alerted(f"{f.cabin}|{f.euro}|{f.far}|{int(not f.out)}", f.back.miles, now)
            if weekly:
                week = []
    if not a.dry_run:
        store.put_cache("radar_week", week, today)
        store.put_cache("radar_ran", today.isoformat(), today)
        store.prune(400)
    return 0
