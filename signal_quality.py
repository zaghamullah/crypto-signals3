"""
Signal Quality Engine V2 (Phase 4).

Scores a candidate signal from 0 to 100 using the weighted parameters of the project proposal:
    HTF trend agreement, market structure, entry confirmation, volume, RSI/MACD momentum, ICT/SMC, risk/reward
then applies independent filters and the score thresholds. Pure functions: no network, no files.

The weights and thresholds are EXPERIMENTAL starting values. Run the engine in "shadow" mode first: the legacy engine
still decides, V2 only records what it would have done, and the results are compared trade by trade.

`f` is a dict of features. Every boolean is True when the item SUPPORTS the trade direction, False when it opposes it,
and None when unknown.
"""

LABELS = {"htf": "Higher-timeframe trend", "structure": "Market structure", "entry": "Entry confirmation",
          "volume": "Volume confirmation", "momentum": "RSI / MACD momentum", "smc": "ICT / SMC confirmation",
          "risk_reward": "Risk / reward"}


def _v(x, unknown=0.0):
    return unknown if x is None else (1.0 if x else 0.0)


def fractions(f):
    """How much of each parameter is satisfied, 0..1, plus short notes on what is missing."""
    n = {}
    h4 = 0.5 if f.get("h4") is None else _v(f["h4"])
    fr = {"htf": 0.6 * h4 + 0.4 * _v(f.get("h1"))}
    if f.get("h4") is False:
        n["htf"] = "4h trend opposes the trade"
    elif f.get("h1") is False:
        n["htf"] = "1h trend does not agree"
    fr["structure"] = 0.6 * _v(f.get("structure")) + 0.4 * _v(f.get("bos"))
    if f.get("structure") is False:
        n["structure"] = "swing structure is not aligned"
    fr["entry"] = 0.47 * _v(f.get("m15")) + 0.33 * _v(f.get("m5")) + 0.20 * _v(f.get("pattern"))
    if f.get("m15") is False or f.get("m5") is False:
        n["entry"] = "15m / 5m timing does not agree"
    fr["volume"] = 0.5 * _v(f.get("taker")) + 0.5 * _v(f.get("volspike"))
    rsi = {"ok": 1.0, "extreme": 0.4}.get(f.get("rsi"), 0.0)
    fr["momentum"] = 0.5 * _v(f.get("macd")) + 0.5 * rsi
    if f.get("macd") is False:
        n["momentum"] = "MACD against the trade"
    fl = f.get("smc") or {}
    fr["smc"] = min(1.0, (5 * bool(fl.get("sweep")) + 4 * bool(fl.get("fvg")) + 4 * bool(fl.get("ob")) + 2 * bool(fl.get("zone"))) / 15)
    rr = f.get("rr") or 0
    fr["risk_reward"] = 1.0 if rr >= 2 else 0.7 if rr >= 1.5 else 0.4 if rr >= 1.2 else 0.0
    return fr, n


def filter_failures(f, cfg):
    """Names (with a reason) of every enabled filter the candidate fails."""
    fl = cfg["filters"]
    bad = []
    if fl.get("weak_trend") and f.get("adx") is not None and f["adx"] < cfg["adx_min"]:
        bad.append(("weak_trend", f"ADX {f['adx']:.0f} is below {cfg['adx_min']:g}: weak trend"))
    if fl.get("sideways") and f.get("range_atr") is not None and f["range_atr"] < 6:
        bad.append(("sideways", "price has been moving sideways in a tight range"))
    if fl.get("low_volume") and f.get("vol_ratio") is not None and f["vol_ratio"] < cfg["low_volume_ratio"]:
        bad.append(("low_volume", f"volume is only {f['vol_ratio']:.0%} of average"))
    if fl.get("high_volatility") and f.get("atr_pct") is not None and f["atr_pct"] > cfg["max_atr_pct"]:
        bad.append(("high_volatility", f"ATR {f['atr_pct']:.1f}% of price is too volatile"))
    if fl.get("conflicting_indicators") and f.get("conflicts", 0) >= 3:
        bad.append(("conflicting_indicators", f"{f['conflicts']} indicator groups disagree with the trade"))
    if fl.get("min_rr") and (f.get("rr") or 0) < cfg["min_rr"]:
        bad.append(("min_rr", f"reward to risk {(f.get('rr') or 0):.2f} is below {cfg['min_rr']:g}"))
    if fl.get("htf_ltf_conflict"):
        if f.get("h4") is False:
            bad.append(("htf_ltf_conflict", "the 4h trend opposes the trade"))
        elif f.get("m15") is False and f.get("m5") is False:
            bad.append(("htf_ltf_conflict", "both 15m and 5m oppose the trade"))
    return bad


def evaluate(f, cfg):
    """Return the V2 decision: score, per-parameter points, verdict, reasons."""
    w = cfg["weights"]
    total_w = sum(w.values()) or 1
    fr, notes = fractions(f)
    keys = {"htf": "htf", "structure": "structure", "entry": "entry", "volume": "volume", "momentum": "momentum",
            "smc": "smc", "risk_reward": "rr"}
    points = {k: round(fr[k] * w[wk] * 100 / total_w, 1) for k, wk in keys.items()}
    score = round(sum(points.values()), 1)
    side_min = cfg["long_min_score"] if f.get("side") == "BUY" else cfg["short_min_score"]
    side_min = max(side_min, cfg["min_score"]) if cfg["min_score"] > side_min else side_min
    failed = filter_failures(f, cfg)
    reasons, verdict = [], "reject"
    if failed:
        reasons = [r for _, r in failed]
    elif score < side_min:
        reasons = [f"score {score:.0f} is below the minimum {side_min}"]
    elif score >= cfg["strong_score"]:
        verdict = "strong"
    else:
        ac = cfg["additional_confirmation"]
        missing = [name for name, need, ok in (("15m", ac["require_15m"], f.get("m15")), ("5m", ac["require_5m"], f.get("m5")))
                   if need and ok is not True]
        if missing:
            reasons = [f"score {score:.0f} needs the {' and '.join(missing)} trend to agree as well"]
        else:
            verdict = "confirmed"
    items = [(LABELS[k], p, f"{LABELS[k]}: {p:.0f}/{round(w[keys[k]] * 100 / total_w)}") for k, p in points.items() if p > 0]
    items += [(LABELS[k], -1, f"{LABELS[k]}: {t}") for k, t in notes.items()]
    return {"score": score, "parts": points, "verdict": verdict, "pass": verdict != "reject",
            "grade": {"strong": "GREAT", "confirmed": "GOOD"}.get(verdict), "reasons": reasons,
            "failed_filters": [n for n, _ in failed], "items": items}
