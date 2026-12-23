"""
Central configuration manager (Phase 2).

config.json may be SPARSE: only the settings you want to change. Order of precedence:
    built-in defaults  <  profile (conservative / balanced / aggressive)  <  old flat keys  <  nested keys in config.json
Every value is validated. A bad value is ignored (the default or profile value is used) and reported.
If config.json is not valid JSON, the last good copy saved in the data folder is used, else the defaults.
Secrets are never stored here: alert settings only name the GitHub secret to read (for example "TELEGRAM_TOKEN").
"""
import copy
import hashlib
import json
import os
import re
import time

CONFIG_VERSION = 2

CONCEPTS = ["rsi", "macd", "divergence", "ema_trend", "cross", "trendline", "bollinger", "support_resistance",
            "volume", "taker_ratio", "candle_patterns", "liquidity_sweep", "bos_choch", "fvg", "order_block",
            "premium_discount"]

_ALERT = lambda bot, chat: {"enabled": True, "bot": bot, "chat": chat, "retries": 2, "cooldown_minutes": 0}

DEFAULTS = {
    "config_version": CONFIG_VERSION,
    "profile": "balanced",
    "ui_mode": "basic",
    "bot": {"name": "", "site_url": ""},
    "timezone": {"display": "Asia/Karachi"},
    "scheduler": {"scan_interval_minutes": 5, "quiet_hours_utc": [], "expire_hours": 72},
    "alerts": {
        "signals": _ALERT("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"),
        "trade_close": _ALERT("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"),
        "status": {**_ALERT("TELEGRAM_STATUS_TOKEN", "TELEGRAM_STATUS_CHAT_ID"), "interval_minutes": 120},
        "daily_summary": {**_ALERT("TELEGRAM_STATUS_TOKEN", "TELEGRAM_STATUS_CHAT_ID"), "time": "22:00", "timezone": "Asia/Karachi"},
    },
    "market": {"top_n": 100, "max_deep": 30},
    "trading": {"signals_enabled": True, "trading_enabled": False, "mode": "paper", "sides": "both"},
    "risk_management": {"max_open": 6, "max_same_side": 4, "max_sl_pct": 4.0, "max_alerts_per_run": 15,
                        "cautious_mode": {"enabled": True, "window": 10, "min_trades": 8, "max_win_rate": 0.2}},
    "signal_engine": {"engine": "legacy", "pre_score": 25, "good_score": 40, "great_score": 60,
                      "min_confirm_layers": 3, "require_daily_trend": False, "btc_filter": True},
    "signal_quality": {
        "min_score": 70, "strong_score": 80, "long_min_score": 70, "short_min_score": 70, "min_rr": 1.5,
        "additional_confirmation": {"require_15m": True, "require_5m": True},
        "weights": {"htf": 20, "structure": 20, "entry": 15, "volume": 10, "momentum": 10, "smc": 15, "rr": 10},
        "filters": {"weak_trend": True, "sideways": True, "low_volume": True, "high_volatility": True,
                    "conflicting_indicators": True, "min_rr": True, "htf_ltf_conflict": True, "news_event": False},
        "adx_min": 18, "low_volume_ratio": 0.5, "max_atr_pct": 6.0,
    },
    "exit_management": {"exit_mode": "atr", "rr": 2.0, "min_rr": 1.5, "smc_buffer": 0.4, "tp_buffer": 0.15},
    "concepts": {c: {"enabled": True, "weight": 1.0} for c in CONCEPTS},
    "logging": {"keep_deliveries": 100},
}

PROFILES = {
    "balanced": {},
    "conservative": {
        "signal_engine": {"pre_score": 30, "good_score": 50, "great_score": 70, "min_confirm_layers": 4},
        "risk_management": {"max_open": 4, "max_same_side": 3, "max_sl_pct": 3.0},
        "signal_quality": {"min_score": 75, "strong_score": 85, "long_min_score": 75, "short_min_score": 75},
    },
    "aggressive": {
        "signal_engine": {"pre_score": 20, "good_score": 35, "great_score": 55, "min_confirm_layers": 2},
        "risk_management": {"max_open": 8, "max_same_side": 5, "max_sl_pct": 5.0},
        "signal_quality": {"min_score": 65, "strong_score": 78, "long_min_score": 65, "short_min_score": 65},
    },
}

# old flat keys (the first config.json format) -> nested path
LEGACY = {
    "top_n": "market.top_n", "pre_score": "signal_engine.pre_score", "good_score": "signal_engine.good_score",
    "great_score": "signal_engine.great_score", "min_confirm_layers": "signal_engine.min_confirm_layers",
    "require_daily_trend": "signal_engine.require_daily_trend", "btc_filter": "signal_engine.btc_filter",
    "max_open": "risk_management.max_open", "max_same_side": "risk_management.max_same_side",
    "max_sl_pct": "risk_management.max_sl_pct", "max_alerts": "risk_management.max_alerts_per_run",
    "rr": "exit_management.rr", "exit_mode": "exit_management.exit_mode", "min_rr": "exit_management.min_rr",
    "smc_buffer": "exit_management.smc_buffer", "tp_buffer": "exit_management.tp_buffer",
    "sides": "trading.sides", "quiet_hours_utc": "scheduler.quiet_hours_utc",
    "site_url": "bot.site_url", "bot_name": "bot.name",
}

SECRET_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,60}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# path -> (kind, lo or choices, hi, ui mode, description).  kind: int float bool str enum list time tz secret
SPEC = {
    "profile": ("enum", ["conservative", "balanced", "aggressive", "custom"], None, "basic", "Preset of thresholds. custom = no preset"),
    "ui_mode": ("enum", ["basic", "advanced", "professional"], None, "basic", "How many settings the dashboard shows"),
    "bot.name": ("str", 0, 30, "basic", "Label added to every Telegram message"),
    "bot.site_url": ("str", 0, 200, "basic", "Dashboard address used in Telegram links (empty = automatic)"),
    "timezone.display": ("tz", None, None, "basic", "Timezone used for display"),
    "scheduler.scan_interval_minutes": ("int", 5, 1440, "advanced", "Intended scan interval. The real interval is the workflow cron (5 minutes at best)"),
    "scheduler.quiet_hours_utc": ("list", None, None, "basic", "Hours (UTC) with no new signals, for example [[22, 6]]"),
    "scheduler.expire_hours": ("int", 1, 720, "advanced", "Close a trade as expired after this many hours"),
    "market.top_n": ("int", 10, 200, "basic", "How many top coins (by USDT volume) to scan"),
    "market.max_deep": ("int", 5, 100, "advanced", "Candidates given the deep multi-timeframe check per run"),
    "trading.signals_enabled": ("bool", None, None, "basic", "Create new signals. Open trades are still monitored when off"),
    "trading.trading_enabled": ("bool", None, None, "basic", "Exchange trading. NOT implemented: always forced off"),
    "trading.mode": ("enum", ["paper", "live"], None, "basic", "paper only: live trading is not implemented"),
    "trading.sides": ("enum", ["both", "buy", "sell"], None, "basic", "Which directions may produce signals"),
    "risk_management.max_open": ("int", 1, 30, "basic", "Maximum trades open at once"),
    "risk_management.max_same_side": ("int", 1, 30, "basic", "Maximum open trades in one direction"),
    "risk_management.max_sl_pct": ("float", 0.5, 15, "basic", "Skip setups whose stop is wider than this %"),
    "risk_management.max_alerts_per_run": ("int", 1, 50, "advanced", "Maximum new signals per run"),
    "risk_management.cautious_mode.enabled": ("bool", None, None, "advanced", "After a bad run only the strongest signals are allowed"),
    "risk_management.cautious_mode.window": ("int", 3, 100, "professional", "Closed trades looked at"),
    "risk_management.cautious_mode.min_trades": ("int", 3, 100, "professional", "Minimum closed trades before it can switch on"),
    "risk_management.cautious_mode.max_win_rate": ("float", 0, 1, "professional", "Switch on at or below this win rate"),
    "signal_engine.engine": ("enum", ["legacy", "shadow", "v2"], None, "basic", "legacy = current logic, shadow = legacy decides and V2 is only recorded, v2 = V2 decides"),
    "signal_engine.pre_score": ("int", 5, 80, "advanced", "First-stage score needed for the deep check"),
    "signal_engine.good_score": ("int", 10, 95, "basic", "Final score for a GOOD signal"),
    "signal_engine.great_score": ("int", 10, 100, "basic", "Final score for a GREAT signal"),
    "signal_engine.min_confirm_layers": ("int", 1, 5, "advanced", "Timeframe layers that must agree"),
    "signal_engine.require_daily_trend": ("bool", None, None, "advanced", "Skip signals the coin's own daily trend opposes"),
    "signal_engine.btc_filter": ("bool", None, None, "advanced", "BTC trend and relative-strength adjustment"),
    "signal_quality.min_score": ("int", 40, 95, "basic", "V2: reject below this score"),
    "signal_quality.strong_score": ("int", 50, 100, "basic", "V2: strong signal from this score"),
    "signal_quality.long_min_score": ("int", 40, 100, "advanced", "V2: minimum score for BUY"),
    "signal_quality.short_min_score": ("int", 40, 100, "advanced", "V2: minimum score for SELL"),
    "signal_quality.min_rr": ("float", 1, 4, "advanced", "V2: minimum reward to risk"),
    "signal_quality.additional_confirmation.require_15m": ("bool", None, None, "professional", "V2: scores between min and strong need the 15m trend to agree"),
    "signal_quality.additional_confirmation.require_5m": ("bool", None, None, "professional", "V2: ...and the 5m trend"),
    "signal_quality.adx_min": ("float", 5, 40, "professional", "V2 weak-trend filter: ADX below this is rejected"),
    "signal_quality.low_volume_ratio": ("float", 0.1, 1, "professional", "V2 low-volume filter: last candle volume below this share of average"),
    "signal_quality.max_atr_pct": ("float", 1, 15, "professional", "V2 high-volatility filter: ATR above this % of price"),
    "exit_management.exit_mode": ("enum", ["atr", "smc"], None, "advanced", "atr = swing stop and fixed reward, smc = FVG / order block / swing levels"),
    "exit_management.rr": ("float", 1, 5, "advanced", "Reward to risk in atr mode"),
    "exit_management.min_rr": ("float", 1, 4, "advanced", "smc mode: minimum reward to risk"),
    "exit_management.smc_buffer": ("float", 0, 2, "professional", "smc mode: stop buffer beyond the level (ATR)"),
    "exit_management.tp_buffer": ("float", 0, 1, "professional", "smc mode: target distance before the level (ATR)"),
    "logging.keep_deliveries": ("int", 10, 500, "professional", "Telegram deliveries remembered for the dashboard"),
}
for _k in ("signals", "trade_close", "status", "daily_summary"):
    SPEC[f"alerts.{_k}.enabled"] = ("bool", None, None, "basic", f"Send {_k.replace('_', ' ')} alerts")
    SPEC[f"alerts.{_k}.bot"] = ("secret", None, None, "advanced", "Name of the GitHub secret holding the bot token")
    SPEC[f"alerts.{_k}.chat"] = ("secret", None, None, "advanced", "Name of the GitHub secret holding the chat id")
    SPEC[f"alerts.{_k}.retries"] = ("int", 0, 5, "professional", "Retries when Telegram fails")
    SPEC[f"alerts.{_k}.cooldown_minutes"] = ("int", 0, 1440, "professional", "Do not repeat an identical message within this time")
SPEC["alerts.status.interval_minutes"] = ("int", 5, 1440, "basic", "Minutes between status alerts")
SPEC["alerts.daily_summary.time"] = ("time", None, None, "basic", "Daily summary time, HH:MM")
SPEC["alerts.daily_summary.timezone"] = ("tz", None, None, "basic", "Timezone of the daily summary time")
for _k in DEFAULTS["signal_quality"]["weights"]:
    SPEC[f"signal_quality.weights.{_k}"] = ("int", 0, 40, "professional", f"V2 weight: {_k}")
for _k in DEFAULTS["signal_quality"]["filters"]:
    SPEC[f"signal_quality.filters.{_k}"] = ("bool", None, None, "advanced", f"V2 filter: {_k.replace('_', ' ')}")
for _k in CONCEPTS:
    SPEC[f"concepts.{_k}.enabled"] = ("bool", None, None, "advanced", f"Use the {_k.replace('_', ' ')} concept in the score")
    SPEC[f"concepts.{_k}.weight"] = ("float", 0, 3, "professional", f"Score multiplier for {_k.replace('_', ' ')}")


def _get(d, path):
    for p in path.split("."):
        if not isinstance(d, dict) or p not in d:
            return None, False
        d = d[p]
    return d, True


def _set(d, path, value):
    parts = path.split(".")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def _flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _tz_ok(name):
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:
        return name.upper() == "UTC"


def _check(path, value):
    """Return (ok, cleaned value or error text)."""
    kind, a, b, _, _ = SPEC[path]
    if kind == "bool":
        return (True, value) if isinstance(value, bool) else (False, "must be true or false")
    if kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, "must be a number"
        v = int(value) if kind == "int" else float(value)
        if kind == "int" and float(value) != v:
            return False, "must be a whole number"
        return (True, v) if a <= v <= b else (False, f"must be between {a} and {b}")
    if kind == "enum":
        v = str(value).lower() if isinstance(value, str) else value
        return (True, v) if v in a else (False, "must be one of " + ", ".join(a))
    if kind == "str":
        return (True, value) if isinstance(value, str) and a <= len(value) <= b else (False, f"must be text up to {b} characters")
    if kind == "secret":
        return (True, value) if isinstance(value, str) and SECRET_RE.match(value) else (False, "must be a secret name like TELEGRAM_TOKEN (capitals, digits, _)")
    if kind == "time":
        return (True, value) if isinstance(value, str) and _TIME_RE.match(value) else (False, "must be HH:MM, for example 22:00")
    if kind == "tz":
        return (True, value) if isinstance(value, str) and _tz_ok(value) else (False, "unknown timezone, for example Asia/Karachi or UTC")
    if kind == "list":
        try:
            v = [[int(x), int(y)] for x, y in value]
            return (True, v) if all(0 <= x <= 24 and 0 <= y <= 24 for x, y in v) else (False, "hours must be 0 to 24")
        except Exception:
            return False, "must look like [[22, 6]]"
    return False, "unsupported"


def _apply(cfg, raw, errors, warnings, label):
    """Copy every valid value from raw (nested) into cfg; report the rest."""
    for path, value in _flatten(raw).items():
        if path in ("config_version",):
            continue
        if path not in SPEC:
            warnings.append(f"{label}{path}: unknown setting (typo?)")
            continue
        ok, res = _check(path, value)
        if ok:
            _set(cfg, path, res)
        else:
            errors.append(f"{label}{path}: {res}; kept the default")


def build(raw):
    """raw (dict from config.json) -> (effective config, errors, warnings)."""
    errors, warnings = [], []
    cfg = copy.deepcopy(DEFAULTS)
    raw = raw if isinstance(raw, dict) else {}
    prof = raw.get("profile", "balanced")
    if prof not in PROFILES and prof != "custom":
        errors.append("profile: must be conservative, balanced, aggressive or custom; using balanced")
        prof = "balanced"
    if prof in PROFILES:
        _merge(cfg, PROFILES[prof])
    cfg["profile"] = prof
    flat = {}
    for k, v in raw.items():
        if k in LEGACY:
            _set(flat, LEGACY[k], v)
        elif k == "daily_summary_hour_utc":
            if v is None:
                _set(flat, "alerts.daily_summary.enabled", False)
            else:
                try:
                    _set(flat, "alerts.daily_summary.time", f"{int(v):02d}:00")
                    _set(flat, "alerts.daily_summary.timezone", "UTC")
                except Exception:
                    errors.append("daily_summary_hour_utc: must be a whole hour 0-23; ignored")
    _apply(cfg, flat, errors, warnings, "")
    nested = {k: v for k, v in raw.items() if k not in LEGACY and k != "daily_summary_hour_utc" and k not in ("profile",)}
    unknown_top = [k for k in nested if k not in DEFAULTS and k != "config_version"]
    for k in unknown_top:
        warnings.append(f"{k}: unknown setting (typo?)")
    _apply(cfg, {k: v for k, v in nested.items() if k in DEFAULTS}, errors, warnings, "")
    se = cfg["signal_engine"]
    if se["great_score"] < se["good_score"]:
        warnings.append("great_score is below good_score; raised to match")
        se["great_score"] = se["good_score"]
    sq = cfg["signal_quality"]
    if sq["strong_score"] < sq["min_score"]:
        warnings.append("strong_score is below min_score; raised to match")
        sq["strong_score"] = sq["min_score"]
    if sum(sq["weights"].values()) != 100:
        warnings.append(f"V2 weights add up to {sum(sq['weights'].values())}, not 100; scores are scaled to 100")
    if raw.get("trading", {}).get("trading_enabled") is True if isinstance(raw.get("trading"), dict) else False:
        warnings.append("trading_enabled=true ignored: exchange trading is not implemented, signals are paper only")
    cfg["trading"]["trading_enabled"] = False
    cfg["trading"]["mode"] = "paper"
    if cfg["scheduler"]["scan_interval_minutes"] < 5:
        cfg["scheduler"]["scan_interval_minutes"] = 5
    return cfg, errors, warnings


def effective_hash(cfg):
    return hashlib.sha1(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:10]


def load(path, data_dir):
    """Load, validate and version the configuration. Returns (cfg, status)."""
    status = {"ok": True, "source": "config.json", "errors": [], "warnings": [], "hash": "", "profile": "", "version": CONFIG_VERSION}
    state_path = os.path.join(data_dir, "config_state.json")
    try:
        with open(state_path) as f:
            cs = json.load(f)
    except Exception:
        cs = {}
    raw = None
    try:
        with open(path) as f:
            raw = json.load(f)
    except FileNotFoundError:
        status["source"] = "defaults"
        raw = {}
    except Exception as e:
        status["errors"].append(f"config.json is not valid JSON ({str(e)[:60]})")
        if isinstance(cs.get("last_good_raw"), dict):
            raw, status["source"] = cs["last_good_raw"], "last good copy"
        else:
            raw, status["source"] = {}, "defaults"
    cfg, errors, warnings = build(raw)
    status["errors"] += errors
    status["warnings"] += warnings
    status["ok"] = not status["errors"]
    status["hash"] = effective_hash(cfg)
    status["profile"] = cfg["profile"]
    try:
        os.makedirs(data_dir, exist_ok=True)
        hist = cs.get("history", [])
        if not hist or hist[-1]["hash"] != status["hash"]:
            old = _flatten(cs.get("effective", {})) if cs.get("effective") else {}
            new = _flatten(cfg)
            changed = [k for k in new if old.get(k) != new[k]][:12] if old else ["first run"]
            hist.append({"hash": status["hash"], "at": int(time.time()), "source": status["source"],
                         "errors": len(status["errors"]), "changed": changed})
        cs["history"] = hist[-50:]
        cs["effective"] = cfg
        if status["source"] == "config.json" and status["ok"]:
            cs["last_good_raw"] = raw
        with open(state_path, "w") as f:
            json.dump(cs, f, indent=1, sort_keys=True)
        status["history"] = cs["history"][-10:]
    except Exception as e:
        status["warnings"].append(f"could not save config history: {str(e)[:60]}")
    return cfg, status


def schema():
    """Everything the dashboard needs to draw a settings form."""
    out = []
    for path, (kind, a, b, mode, desc) in SPEC.items():
        v, _ = _get(DEFAULTS, path)
        out.append({"path": path, "kind": kind, "choices": a if kind == "enum" else None,
                    "min": a if kind in ("int", "float") else None, "max": b if kind in ("int", "float") else None,
                    "mode": mode, "default": v, "description": desc})
    return {"config_version": CONFIG_VERSION, "profiles": {k: v for k, v in PROFILES.items()}, "settings": out}
