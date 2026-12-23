"""
Multi-market history study (crypto, forex, indices, stocks, commodities).
Runs the bot's own rules on DAILY candles of many markets over up to ~18 years, with an older
in-sample part (first 60%) and a newer out-of-sample part (last 40%), compares them with an
"always long / always short" control, and scores every concept (FVG, sweeps, S/R, trend ...) on its own.
Free data: Binance (crypto), Yahoo Finance with Stooq as backup (the rest). Past data only, no fees.
"""
import csv
import html
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import threading

import signal_once as S

CANDLES = max(800, min(6000, int(os.getenv("HS_CANDLES") or 4500)))
STEP = max(1, int(os.getenv("HS_STEP") or 3))
WINDOW, HORIZON, SPLIT = 300, 30, 0.6
UA = {"User-Agent": "Mozilla/5.0 (compatible; signal-study)"}

# (name, class, yahoo symbol, stooq symbol)
MARKETS = (
    [(s, "crypto", None, None) for s in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "LTCUSDT", "TRXUSDT", "LINKUSDT", "SOLUSDT")]
    + [("EURUSDT", "forex", None, None), ("GBPUSDT", "forex", None, None), ("AUDUSDT", "forex", None, None), ("PAXGUSDT", "commodities", None, None)]
    + [("EURUSD", "forex", "EURUSD=X", "eurusd"), ("GBPUSD", "forex", "GBPUSD=X", "gbpusd"), ("USDJPY", "forex", "JPY=X", "usdjpy"),
       ("AUDUSD", "forex", "AUDUSD=X", "audusd"), ("USDCAD", "forex", "CAD=X", "usdcad"), ("USDCHF", "forex", "CHF=X", "usdchf"),
       ("NZDUSD", "forex", "NZDUSD=X", "nzdusd")]
    + [("S&P 500", "indices", "^GSPC", "^spx"), ("Nasdaq 100", "indices", "^NDX", "^ndx"), ("Dow Jones", "indices", "^DJI", "^dji"),
       ("FTSE 100", "indices", "^FTSE", "^ukx"), ("Nikkei 225", "indices", "^N225", "^nkx"), ("DAX", "indices", "^GDAXI", "^dax")]
    + [(t, "stocks", t, t.lower() + ".us") for t in ("AAPL", "MSFT", "AMZN", "JPM", "XOM", "KO", "WMT", "JNJ")]
    + [("Gold", "commodities", "GC=F", "xauusd"), ("Crude oil", "commodities", "CL=F", "cl.f")]
)


_dead, _lock, _last = {}, threading.Lock(), [0.0]


def http(url, pace=0.0):
    """Download with a short timeout. After two failures a host is skipped so the run does not sit waiting."""
    host = urllib.parse.urlparse(url).netloc
    if _dead.get(host, 0) >= 2:
        raise RuntimeError(f"{host} unreachable from this runner (skipped)")
    if pace:
        with _lock:                                   # free plans limit requests per minute
            time.sleep(max(0.0, _last[0] + pace - time.time()))
            _last[0] = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
            return r.read().decode()
    except Exception:
        _dead[host] = _dead.get(host, 0) + 1
        raise


def pack(rows):
    rows = [r for r in rows if all(x is not None for x in r[:6]) and r[2] >= r[3] > 0]
    rows = rows[-CANDLES:]
    if len(rows) < WINDOW + 150:
        return None
    return {"t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows], "l": [r[3] for r in rows],
            "c": [r[4] for r in rows], "v": [r[5] for r in rows], "tb": [r[6] for r in rows]}


def yahoo(sym):
    j = json.loads(http(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=max&interval=1d"))
    res = j["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    return pack([(t, q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i] or 0, (q["volume"][i] or 0) / 2)
                 for i, t in enumerate(res["timestamp"])])


def stooq(code):
    out = []
    for i, r in enumerate(csv.DictReader(io.StringIO(http(f"https://stooq.com/q/d/l/?s={urllib.parse.quote(code)}&i=d")))):
        try:
            v = float(r.get("Volume") or 0)
            out.append((i, float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]), v, v / 2))
        except (KeyError, ValueError):
            continue
    return pack(out)


TD = {"EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "AUDUSD": "AUD/USD", "USDCAD": "USD/CAD", "USDCHF": "USD/CHF",
      # indices and commodities are not on the free plan, so use US-listed ETFs that track them
      "NZDUSD": "NZD/USD", "S&P 500": "SPY", "Nasdaq 100": "QQQ", "Dow Jones": "DIA", "FTSE 100": "EWU", "Nikkei 225": "EWJ",
      "DAX": "EWG", "Gold": "GLD", "Crude oil": "USO"}


def twelve(name):
    key = os.getenv("TWELVEDATA_KEY")
    if not key:
        raise RuntimeError("no TWELVEDATA_KEY")
    j = json.loads(http(f"https://api.twelvedata.com/time_series?symbol={urllib.parse.quote(TD.get(name, name))}"
                        f"&interval=1day&outputsize=5000&apikey={key}", pace=8.0))
    if "values" not in j:
        raise RuntimeError(str(j.get("message", "no data"))[:80])
    v = j["values"][::-1]
    return pack([(i, float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x.get("volume") or 0),
                  float(x.get("volume") or 0) / 2) for i, x in enumerate(v)])


def binance_daily(sym):
    rows, end = [], None
    while len(rows) < CANDLES + 1:
        r = S.binance(f"/api/v3/klines?symbol={sym}&interval=1d&limit=1000" + (f"&endTime={end}" if end else ""))
        if not r:
            break
        rows = r + rows
        end = r[0][0] - 1
        if len(r) < 1000:
            break
    return pack([(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5]), float(x[9])) for x in rows[:-1]])


def load(m):
    name, cls, ysym, ssym = m
    fetchers = [lambda: binance_daily(name)] if ysym is None else [lambda: twelve(name), lambda: yahoo(ysym), lambda: stooq(ssym)]
    for f in fetchers:
        try:
            D = f()
            if D:
                return name, cls, D
        except Exception as e:
            print(f"{name}: {e}", flush=True)
    return name, cls, None


def resolve(D, i, side, entry, sl, tp, dist):
    n, buy = len(D["c"]), side == "BUY"
    for j in range(i + 1, min(i + 1 + HORIZON, n)):
        if (D["l"][j] <= sl) if buy else (D["h"][j] >= sl):
            return -1.0, j
        if (D["h"][j] >= tp) if buy else (D["l"][j] <= tp):
            return S.RR, j
    j = min(i + HORIZON, n - 1)
    last = D["c"][j]
    return ((last - entry) if buy else (entry - last)) / dist, j


def norm(cat, text):
    return f"{cat}: " + re.sub(r"\s+", " ", re.sub(r"[\d.,]+%?", "#", text.split(" (")[0])).strip()


def htf(c, i, buy):
    """Does this market's own weekly / monthly trend (sampled from daily closes up to day i) agree with the trade?"""
    want, out = (1 if buy else -1), {}
    for name, k in (("weekly", 5), ("monthly", 21)):
        idx = list(range(i, -1, -k))[:120][::-1]
        out[name] = (S.trend_dir([c[j] for j in idx]) == want) if len(idx) >= 35 else None
    return out


def study(D, reg=None):
    n = len(D["c"])
    split = int(n * SPLIT)
    sig, base, free = [], [], WINDOW
    for i in range(WINDOW, n - 2, STEP):
        d = {k: v[i - WINDOW + 1:i + 1] for k, v in D.items()}
        d["now"] = d["c"][-1]
        r = S.analyze_full(d)
        entry, atr = d["now"], r["atr"]
        for side in ("BUY", "SELL"):
            sl, tp, dist = S.trade_levels(d, side, entry, atr)
            R, jend = resolve(D, i, side, entry, sl, tp, dist)
            base.append({"side": side, "R": R, "oos": i >= split})
            if abs(r["score"]) >= S.PRE_SCORE and (r["score"] > 0) == (side == "BUY") and i >= free:
                con = [norm(c, t) for c, items in r["parts"].items() for p, t in items if (p > 0) == (side == "BUY") and p != 0]
                day = D["t"][i] // 86400000 - 1                  # trend known at the previous daily close
                gate = None if reg is None or day not in reg else reg[day] == (side == "BUY")
                sig.append({"side": side, "R": R, "oos": i >= split, "con": con, "gate": gate, "htf": htf(D["c"], i, side == "BUY")})
                free = jend + 1                              # one signal at a time per market
    return sig, base


def st(tr):
    if not tr:
        return None
    w = [t["R"] for t in tr if t["R"] > 0]
    lo = [t["R"] for t in tr if t["R"] <= 0]
    return {"n": len(tr), "wr": len(w) / len(tr) * 100, "ex": sum(t["R"] for t in tr) / len(tr)}


def line(label, s):
    return f"{label}: no data" if not s else f"{label}: {s['n']} · {s['wr']:.0f}% · {s['ex']:+.2f}R"


MATCH = []


def matched(b):
    """Control with the SAME long/short mix as the rules (removes the free ride of a rising or falling market)."""
    rn = [t for t in b["sig"] if t["oos"]]
    lg = st([t for t in b["base"] if t["oos"] and t["side"] == "BUY"])
    sh = st([t for t in b["base"] if t["oos"] and t["side"] == "SELL"])
    if not rn or not lg or not sh:
        return []
    pb = sum(1 for t in rn if t["side"] == "BUY") / len(rn)
    m = pb * lg["ex"] + (1 - pb) * sh["ex"]
    MATCH.append((len(rn), m))
    return [f"Same long/short mix as the rules, newer: {m:+.2f}R ({pb:.0%} long)"]


def main():
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:
        loaded = list(ex.map(load, MARKETS))
    failed = [n for n, c, D in loaded if D is None]
    data = [(n, c, D) for n, c, D in loaded if D]
    print(f"loaded {len(data)} / {len(MARKETS)} markets in {time.time() - t0:.0f}s; failed: {failed}", flush=True)
    by = {}
    btc = next((D for n, c, D in data if n == "BTCUSDT"), None)
    reg = None
    if btc:
        e50, e200 = S.ema(btc["c"], 50), S.ema(btc["c"], 200)
        reg = {btc["t"][i] // 86400000: e50[i] > e200[i] for i in range(200, len(btc["c"]))}
    for name, cls, D in data:
        sig, base = study(D, reg if cls == "crypto" else None)
        b = by.setdefault(cls, {"sig": [], "base": [], "n": 0, "years": 0.0})
        b["sig"] += sig
        b["base"] += base
        b["n"] += 1
        b["years"] += len(D["c"]) / (365 if cls == "crypto" else 252)
        print(f"{name}: {len(sig)} signals ({time.time() - t0:.0f}s)", flush=True)

    head = [f"🌍 <b>Multi-market history study</b> · daily candles · {len(data)} of {len(MARKETS)} markets loaded"]
    if failed:
        head.append("Could not load: " + ", ".join(failed))
    head.append(f"First 60% of each history is in-sample (older), last 40% is out-of-sample (newer). R = multiples of the stop distance; break-even win rate is {100 / (1 + S.RR):.0f}%.")
    blocks = ["\n".join(head)]
    allsig = []
    for cls, b in sorted(by.items()):
        allsig += b["sig"]
        L = lambda tr, o, side=None: st([t for t in tr if t["oos"] == o and (side is None or t["side"] == side)])
        blocks.append("\n".join([
            f"<b>{cls.upper()}</b> · {b['n']} markets · about {b['years'] / b['n']:.0f} years each",
            line("Rules, older", L(b["sig"], False)), line("Rules, newer", L(b["sig"], True)),
            line("Always long, newer", L(b["base"], True, "BUY")), line("Always short, newer", L(b["base"], True, "SELL"))]
            + matched(b)))

    oos, ins = st([t for t in allsig if t["oos"]]), st([t for t in allsig if not t["oos"]])
    ctl = st([t for c in by.values() for t in c["base"] if t["oos"]])
    stats = {}
    for t in allsig:
        for c in set(t["con"]):
            stats.setdefault(c, []).append(t)
    rows = []
    for c, tr in stats.items():
        a, o = st([t for t in tr if not t["oos"]]), st([t for t in tr if t["oos"]])
        if a and o and a["n"] >= 60 and o["n"] >= 60:
            rows.append((o["ex"], c, a, o))
    rows.sort(reverse=True)
    both = [r for r in rows if r[2]["ex"] > 0 and r[3]["ex"] > 0]
    sc = ["<b>Concept scorecard</b> · each concept alone, trades where it supported the signal (newer R / older R)"]
    fmt = lambda r: f"{html.escape(r[1])}: {r[3]['n']} · {r[3]['wr']:.0f}% · {r[3]['ex']:+.2f}R / {r[2]['ex']:+.2f}R"
    if rows:
        if len(rows) <= 14:
            sc += [fmt(r) for r in rows]
        else:
            sc += ["Best newer results:"] + [fmt(r) for r in rows[:8]] + ["", "Worst newer results:"] + [fmt(r) for r in rows[-6:]]
    else:
        sc.append("No concept had 60 or more trades in both periods. Run again with step 1 for more trades.")
    blocks.append("\n".join(sc))
    gated = [t for t in allsig if t.get("gate") is True]
    lab = ["<b>Does higher-timeframe alignment help?</b> (all markets, rules only)"]
    for name in ("weekly", "monthly"):
        for flag, word in ((True, "agrees"), (False, "disagrees")):
            sel = [t for t in allsig if t["htf"][name] is flag]
            lab += [line(f"{name} trend {word}, newer", st([t for t in sel if t["oos"]])), line(f"{name} trend {word}, older", st([t for t in sel if not t["oos"]]))]
    lab.append("Worth using only if 'agrees' is clearly better than 'disagrees' in BOTH periods.")
    blocks.insert(-1, "\n".join(lab)) if False else None
    verdict = [f"<b>Summary</b>", line("All rules, older", ins), line("All rules, newer", oos), line("Control (long and short at every step, newer)", ctl),
               f"Concepts positive in BOTH periods: {len(both)} of {len(rows)} tested."]
    if gated:
        verdict.append(line("Crypto with BTC regime gate, older", st([t for t in gated if not t["oos"]])))
        verdict.append(line("Crypto with BTC regime gate, newer", st([t for t in gated if t["oos"]])))
        verdict.append("(Gate: BUY only when the BTC daily trend is up, SELL only when it is down.)")
    if oos and MATCH:
        mm = sum(n * m for n, m in MATCH) / sum(n for n, _ in MATCH)
        verdict.append(f"Fair control with the rules' own long/short mix (newer): {mm:+.2f}R. "
                       f"Rules beat it by {oos['ex'] - mm:+.2f}R per trade. This is the number that matters, because a rising market flatters long trades.")
    if oos and ctl:
        verdict.append(("The rules beat the control by " if oos["ex"] > ctl["ex"] else "The rules did NOT beat the control: ")
                       + f"{oos['ex'] - ctl['ex']:+.2f}R per trade in the newer period.")
    verdict.append("With this many concepts some look good by luck alone. Trust only those that are positive in both periods with a large sample. "
                   "Daily candles, no fees, and the stocks are today's big names (survivorship bias flatters long trades).")
    blocks.append("\n".join(verdict))
    blocks.insert(len(blocks) - 1, "\n".join(lab))
    msg = "\n\n".join(blocks)
    print(re.sub(r"<[^>]+>", "", msg))
    for chunk in [blocks[i:i + 3] for i in range(0, len(blocks), 3)]:
        S.send_telegram("\n\n".join(chunk), status=True)
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(re.sub(r"<[^>]+>", "", msg) + "\n")


if __name__ == "__main__":
    main()
