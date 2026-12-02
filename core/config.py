"""Configuration loader. Robots get a read-only view: they cannot change limits or capital."""
import copy, json, os
from types import MappingProxyType

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
USER_SETTINGS = os.path.join(ROOT, "data", "user_settings.json")  # written only by the control panel


def _freeze(o):
    if isinstance(o, dict):
        return MappingProxyType({k: _freeze(v) for k, v in o.items()})
    if isinstance(o, list):
        return tuple(_freeze(v) for v in o)
    return o


def load(path=CONFIG_PATH):
    cfg = json.load(open(path))
    if os.path.exists(USER_SETTINGS) and path == CONFIG_PATH:
        user = json.load(open(USER_SETTINGS))
        for k in ("risk_profile", "trading_frequency", "main_focus", "secondary_focus"):
            if k in user:
                cfg["account"][k] = user[k]
        if "trade_crypto" in user:
            cfg["trade_crypto"] = bool(user["trade_crypto"])
        if "limits" in user:  # explicit user overrides of individual limits
            prof = cfg["account"]["risk_profile"]
            cfg["risk_profiles"][prof] = {**cfg["risk_profiles"][prof], **{k: float(v) for k, v in user["limits"].items()}}
    cfg["limits"] = cfg["risk_profiles"][cfg["account"]["risk_profile"]]
    freq = cfg["account"].get("trading_frequency", "limited")
    if freq == "limited":  # limited trading frequency caps new entries further
        cfg["limits"] = {**cfg["limits"], "max_trades_per_day": min(cfg["limits"]["max_trades_per_day"], 4)}
    cfg["live_trading"]["enabled"] = False  # live trading can never be switched on from config in this version
    return _freeze(cfg)


def save_user_settings(changes):
    """Called by the control panel only (a human action)."""
    cur = json.load(open(USER_SETTINGS)) if os.path.exists(USER_SETTINGS) else {}
    cur.update(changes)
    os.makedirs(os.path.dirname(USER_SETTINGS), exist_ok=True)
    json.dump(cur, open(USER_SETTINGS, "w"), indent=2)
    return cur


def universe(cfg):
    syms = list(cfg["universe"]["ai_tech"]) + list(cfg["universe"]["etfs"]) + list(cfg["universe"]["major"])
    syms += [x for x in cfg["universe"].get("high_volatility", ()) if x not in syms]
    if cfg["trade_crypto"]:
        syms += list(cfg["universe"]["crypto"])
    return syms


def thaw(o):
    if isinstance(o, MappingProxyType):
        return {k: thaw(v) for k, v in o.items()}
    if isinstance(o, tuple):
        return [thaw(v) for v in o]
    return copy.copy(o)
