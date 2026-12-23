"""Regression tests: python -m unittest discover -s tests -v   (no network, no secrets needed)"""
import copy
import json
import os
import random
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp()
for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_STATUS_TOKEN", "TELEGRAM_STATUS_CHAT_ID"):
    os.environ.pop(k, None)

import config_manager as C          # noqa: E402
import signal_quality as Q          # noqa: E402
import signal_once as S             # noqa: E402


def candles(seed, n=300, drift=0.0005):
    rnd, c = random.Random(seed), [100.0]
    for _ in range(n - 1):
        c.append(max(0.01, c[-1] * (1 + rnd.gauss(drift, 0.01))))
    o = [c[0]] + c[:-1]
    return {"o": o, "h": [max(a, b) * 1.003 for a, b in zip(o, c)], "l": [min(a, b) * 0.997 for a, b in zip(o, c)],
            "c": c, "v": [100 + 50 * rnd.random() for _ in c], "tb": [55] * n, "t": list(range(n)), "now": c[-1]}


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


class ConfigTests(unittest.TestCase):
    def build(self, raw):
        return C.build(raw)

    def test_defaults_are_valid_and_safe(self):
        cfg, err, warn = self.build({})
        self.assertEqual(err, [])
        self.assertFalse(cfg["trading"]["trading_enabled"])
        self.assertEqual(cfg["trading"]["mode"], "paper")
        self.assertEqual(cfg["alerts"]["status"]["interval_minutes"], 120)

    def test_shipped_config_files_are_valid(self):
        for name in ("config.json", "config.full.json"):
            with open(os.path.join(ROOT, name)) as f:
                _, err, warn = self.build(json.load(f))
            self.assertEqual(err, [], name)

    def test_old_flat_keys_still_work(self):
        cfg, err, _ = self.build({"good_score": 45, "max_open": 3, "rr": 2.5, "daily_summary_hour_utc": 17})
        self.assertEqual((cfg["signal_engine"]["good_score"], cfg["risk_management"]["max_open"], cfg["exit_management"]["rr"]), (45, 3, 2.5))
        self.assertEqual((cfg["alerts"]["daily_summary"]["time"], cfg["alerts"]["daily_summary"]["timezone"]), ("17:00", "UTC"))

    def test_profile_then_user_values(self):
        cfg, _, _ = self.build({"profile": "conservative", "signal_engine": {"good_score": 45}})
        self.assertEqual(cfg["signal_engine"]["good_score"], 45)          # user value wins
        self.assertEqual(cfg["risk_management"]["max_open"], 4)           # profile value kept

    def test_bad_values_fall_back_and_are_reported(self):
        cfg, err, warn = self.build({"signal_engine": {"engine": "turbo", "pre_score": 999}, "alerts": {"status": {"bot": "bad name"}}, "typo": 1})
        self.assertEqual(cfg["signal_engine"]["engine"], "legacy")
        self.assertEqual(cfg["signal_engine"]["pre_score"], 25)
        self.assertEqual(len(err), 3)
        self.assertTrue(any("typo" in w for w in warn))

    def test_live_trading_can_never_be_switched_on(self):
        cfg, _, warn = self.build({"trading": {"trading_enabled": True, "mode": "live"}})
        self.assertFalse(cfg["trading"]["trading_enabled"])
        self.assertEqual(cfg["trading"]["mode"], "paper")

    def test_broken_json_uses_last_good_copy(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "config.json")
        write(p, json.dumps({"signal_engine": {"engine": "shadow"}}))
        cfg, st = C.load(p, d)
        self.assertEqual(cfg["signal_engine"]["engine"], "shadow")
        write(p, "{ broken")
        cfg, st = C.load(p, d)
        self.assertEqual((cfg["signal_engine"]["engine"], st["source"]), ("shadow", "last good copy"))
        self.assertFalse(st["ok"])

    def test_history_records_changes(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "config.json")
        write(p, "{}")
        C.load(p, d)
        write(p, json.dumps({"risk_management": {"max_open": 3}}))
        _, st = C.load(p, d)
        self.assertEqual(len(st["history"]), 2)
        self.assertIn("risk_management.max_open", st["history"][-1]["changed"])


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(C.DEFAULTS["signal_quality"])
        self.f = dict(side="BUY", h4=True, h1=True, structure=True, bos=True, m15=True, m5=True, pattern=True, taker=True,
                      volspike=True, macd=True, rsi="ok", smc=dict(sweep=True, fvg=True, ob=True, zone=True), rr=2.2,
                      adx=28, vol_ratio=1.4, atr_pct=2.0, range_atr=12, conflicts=0)

    def test_full_agreement_is_strong_and_scores_100(self):
        e = Q.evaluate(self.f, self.cfg)
        self.assertEqual((e["verdict"], round(e["score"])), ("strong", 100))

    def test_each_filter_rejects(self):
        for change, name in (({"adx": 10}, "weak_trend"), ({"vol_ratio": 0.2}, "low_volume"), ({"atr_pct": 9}, "high_volatility"),
                             ({"rr": 1.1}, "min_rr"), ({"h4": False}, "htf_ltf_conflict"), ({"conflicts": 3}, "conflicting_indicators"),
                             ({"range_atr": 3}, "sideways")):
            e = Q.evaluate({**self.f, **change}, self.cfg)
            self.assertFalse(e["pass"], name)
            self.assertIn(name, e["failed_filters"])

    def test_filter_can_be_switched_off(self):
        self.cfg["filters"]["weak_trend"] = False
        self.assertTrue(Q.evaluate({**self.f, "adx": 10}, self.cfg)["pass"])

    def test_middle_band_needs_lower_timeframes(self):
        mid = {**self.f, "bos": False, "pattern": None, "volspike": None, "smc": dict(sweep=True, fvg=True, ob=False, zone=False)}
        self.assertEqual(Q.evaluate(mid, self.cfg)["verdict"], "confirmed")
        self.cfg["filters"]["htf_ltf_conflict"] = False
        self.assertEqual(Q.evaluate({**mid, "m5": False}, self.cfg)["verdict"], "reject")

    def test_separate_minimum_for_sell(self):
        self.cfg["short_min_score"] = 90
        mid = {**self.f, "bos": False, "pattern": None, "volspike": None, "smc": dict(sweep=True, fvg=True, ob=False, zone=False)}
        self.assertTrue(Q.evaluate(mid, self.cfg)["pass"])
        self.assertFalse(Q.evaluate({**mid, "side": "SELL"}, self.cfg)["pass"])


class EngineTests(unittest.TestCase):
    def test_analysis_runs_on_many_random_series(self):
        for seed in range(40):
            r = S.analyze_full(candles(seed, drift=(seed % 5 - 2) * 0.001))
            self.assertTrue(-100 <= r["score"] <= 100)

    def test_stop_and_target_are_on_the_right_side(self):
        for seed in range(30):
            d = candles(seed)
            atr = S.atr_of(d)
            for side in ("BUY", "SELL"):
                for lv in (S.trade_levels(d, side, d["now"], atr), S.smc_levels(d, side, d["now"], atr)):
                    if lv:
                        sl, tp, dist = lv
                        self.assertTrue(sl < d["now"] < tp if side == "BUY" else tp < d["now"] < sl)

    def test_concept_switch_removes_points(self):
        d = candles(3)
        base = S.analyze_full(dict(d))
        S.CONCEPT_CFG = {"rsi": {"enabled": False, "weight": 1.0}}
        try:
            off = S.analyze_full(dict(d))
        finally:
            S.CONCEPT_CFG = {}
        self.assertTrue(any("RSI " in t for v in base["parts"].values() for _, t in v))
        self.assertFalse(any("RSI " in t for v in off["parts"].values() for _, t in v))

    def test_alerts_use_the_bot_and_chat_named_in_config(self):
        sent = []
        S.http_json = lambda u, d=None: sent.append((u.split("/bot")[1].split("/")[0], d["chat_id"])) or {}
        S.STATE_REF = None
        os.environ.update({"TELEGRAM_TOKEN": "MAIN", "TELEGRAM_CHAT_ID": "C1", "TELEGRAM_STATUS_TOKEN": "STAT", "TELEGRAM_STATUS_CHAT_ID": "C2"})
        S.TOKEN, S.CHAT_ID = "MAIN", "C1"
        S.deliver("signals", "a")
        S.deliver("trade_close", "b")
        S.deliver("status", "c")
        S.deliver("daily_summary", "d")
        self.assertEqual(sent, [("MAIN", "C1"), ("MAIN", "C1"), ("STAT", "C2"), ("STAT", "C2")])
        S.ALERTS["status"]["enabled"] = False
        sent.clear()
        S.deliver("status", "x")
        self.assertEqual(sent, [])
        S.ALERTS["status"]["enabled"] = True

    def test_identical_alert_is_not_sent_twice(self):
        sent = []
        S.http_json = lambda u, d=None: sent.append(1) or {}
        S.TOKEN, S.CHAT_ID = "MAIN", "C1"
        S.STATE_REF = {}
        S.deliver("signals", "same text")
        S.deliver("signals", "same text")
        S.STATE_REF = None
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
