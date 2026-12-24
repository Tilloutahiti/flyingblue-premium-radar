import datetime as dt
import random
import tempfile
import unittest
from pathlib import Path

from radar import analysis, emailer
from radar.config import Config
from radar.names import n
from radar.store import Store

TODAY = dt.date(2027, 1, 10)
PAIRS = [("CDG", "JFK"), ("AMS", "JFK"), ("CDG", "NRT"), ("AMS", "NRT"), ("CDG", "GRU"), ("AMS", "GRU"),
         ("CDG", "YUL"), ("AMS", "LAX"), ("CDG", "SIN"), ("AMS", "SIN"), ("CDG", "JNB"), ("AMS", "CPT"),
         ("CDG", "BKK"), ("AMS", "ICN"), ("CDG", "MEX"), ("AMS", "PTY"), ("CDG", "BOG"), ("AMS", "LIM"),
         ("CDG", "ABJ"), ("AMS", "NBO"), ("CDG", "DKR"), ("CDG", "PPT"), ("AMS", "DEN"), ("CDG", "SEA")]


def row(o, d, day, miles, airline="AF", seats=2):
    return {"ID": f"{o}{d}{day}{miles}", "Date": day.isoformat(), "Route": {"OriginAirport": o, "DestinationAirport": d},
            "JAvailable": True, "JMileageCost": str(miles), "JTotalTaxes": 30000, "TaxesCurrency": "EUR",
            "JAirlines": airline, "JRemainingSeats": seats, "JDirect": True}


def dataset(cheap_day=None):
    cfg = Config()
    random.seed(1)
    raw = []
    for o, d in PAIRS:
        km = cfg.distance_km(o, d)
        base = int(28 * km ** 0.78 / 500) * 500 + 20000
        for i in range(30, 330, 3):
            day = TODAY + dt.timedelta(days=i)
            raw.append(row(o, d, day, base + random.choice([0, 0, 5000, 10000, 15000])))
            raw.append(row(d, o, day, base + random.choice([0, 5000, 10000])))
    # an anomaly: Paris -> Tokyo business at 36 000 on 3 dates; a Delta-only flight that must be ignored
    for i in (120, 150, 151):
        raw.append(row("CDG", "NRT", TODAY + dt.timedelta(days=i), 36000))
    raw.append(row("CDG", "JFK", TODAY + dt.timedelta(days=100), 20000, airline="DL"))
    if cheap_day:
        raw.append(row("AMS", "SIN", cheap_day, 40000))
    return cfg, raw


class RadarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "h.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_anomaly_found_and_delta_ignored(self):
        cfg, raw = dataset()
        rows = analysis.parse(cfg, raw, "business", {"AF", "KL"}, 1500)
        self.assertFalse(any(r.airlines == ["DL"] for r in rows))
        res = analysis.analyse(cfg, rows, self.store, TODAY)
        top = res["anomaly"][0]
        self.assertEqual((top.euro, top.far, top.out, top.miles), ("PAR", "TYO", True, 36000))
        self.assertEqual(len(top.dates), 3)
        self.assertFalse(res["fresh"])          # first scan = baseline only

    def test_fresh_seats_next_scan(self):
        cfg, raw = dataset()
        analysis.analyse(cfg, analysis.parse(cfg, raw, "business", {"AF", "KL"}, 1500), self.store, TODAY)
        cfg, raw = dataset(cheap_day=TODAY + dt.timedelta(days=200))
        res = analysis.analyse(cfg, analysis.parse(cfg, raw, "business", {"AF", "KL"}, 1500), self.store, TODAY)
        self.assertTrue(any(f.far == "SIN" and f.miles == 40000 for f in res["fresh"] + res["anomaly"]))

    def test_both_directions_become_one(self):
        cfg, raw = dataset()
        for i in (130, 160):
            raw.append(row("NRT", "CDG", TODAY + dt.timedelta(days=i), 36000))
        res = analysis.analyse(cfg, analysis.parse(cfg, raw, "business", {"AF", "KL"}, 1500), self.store, TODAY)
        tyo = [f for f in res["anomaly"] if f.far == "TYO"]
        self.assertEqual(len(tyo), 1)
        self.assertIsNotNone(tyo[0].back)
        _, text = emailer.render(cfg, res, dt.datetime(2027, 1, 10, 6), 1.1)
        self.assertIn("Paris ⇄ Tokyo · Business", text)
        self.assertIn("Retour : ", text)

    def test_email(self):
        cfg, raw = dataset()
        res = analysis.analyse(cfg, analysis.parse(cfg, raw, "business", {"AF", "KL"}, 1500), self.store, TODAY)
        res["anomaly"][0].cash = 2400
        html, text = emailer.render(cfg, res, dt.datetime(2027, 1, 10, 6), 1.1)
        self.assertIn("Paris → Tokyo · Business", text)
        self.assertIn(f"{n(36000)} miles + 300 €", text)
        self.assertIn("origins=CDG&destinations=NRT", text)
        self.assertIn("1 anomalie\n", text)
        self.assertIn("1 mile = 5,8 c€", text)
        self.assertIn("seats.aero/search?", html)
        self.assertIn("connections=CDG:A-20270510%3ENRT:A&amp;bookingFlow=REWARD", html)
        self.assertNotIn("d'habitude", text)
        f = res["anomaly"][0]
        f.out, f.others = False, [("AMS", 36000, 300)]
        self.assertIn("Aussi vers Amsterdam", "\n".join(emailer.facts(cfg, f, 1.1)))


if __name__ == "__main__":
    unittest.main()
