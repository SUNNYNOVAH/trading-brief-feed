"""goldmap - daily gold options checklist, strike rule and dealer map.

Reads the Barchart CSVs you download for gold options (GC futures options),
works out its own Greeks (Black-76) from the bid/ask prices, and prints:

  * one strike -> one XAUUSD level, with entry / stop loss / target
  * the six dealer-map levels
  * a chart (PNG), a journal row (journal.csv) and the dealer map (dealer_maps.csv)
  * optionally a NinjaTrader 8 order file (Sim101 by default)

Only Python's standard library is needed. matplotlib is optional (for the chart).

Usage examples (Windows: just double-click run.bat):
  python goldmap.py --downloads --spot 3642.5
  python goldmap.py prices.csv other_prices.csv --spot 3642.5
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))

# ---- the user's rules -------------------------------------------------------
# per market: stop/target in points, broker symbol, NinjaTrader roots, expiry time (CT)
MARKETS = {
    "gc": {"name": "gold", "stop": 10, "target": 15, "spot": "XAUUSD", "micro": "MGC", "full": "GC",
           "expiry_ct": 12.5, "sweep": 20, "atm": "Gold10x15", "twelvedata": "XAU/USD"},
    # NQ stop/target scaled to NQ's bigger point moves (assumption, revisit after the first week)
    "nq": {"name": "nq", "stop": 60, "target": 90, "spot": "NQ futures (Tradovate)", "micro": "MNQ", "full": "NQ",
           "expiry_ct": 15.0, "sweep": 100, "atm": "NQ60x90", "twelvedata": None},
    # ES: about the same ~0.2% move as NQ's 60 points (assumption)
    "es": {"name": "es", "stop": 15, "target": 22.5, "spot": "ES futures (Tradovate)", "micro": "MES",
           "full": "ES", "expiry_ct": 15.0, "sweep": 25, "atm": "ES15x22", "twelvedata": None},
}
STOP_PTS = MARKETS["gc"]["stop"]
TARGET_PTS = MARKETS["gc"]["target"]
MIN_IV = 0.10          # remove rows with IV under 10 %
FRESH_HOURS = 3        # remove rows whose last trade is older than 3 hours
EXPIRY_HOUR_CT = 12.5  # gold weekly options stop trading ~12:30 CT (assumption); NQ 15:00 CT
IV_HISTORY_MIN = 5     # days of ATM IV history needed before Low/High IV is judged

LEVEL_NAMES = {
    3: "Upper Ceiling Inventory",
    2: "Dealer Reclaim Gate",
    1: "Active Dealer Resistance / Immediate Hedge Wall",
    4: "Stabilisation Support",
    5: "Primary Hedge Wall",
    6: "Sweep Trap / Dealer Absorption",
}
MONTH_CODES = "FGHJKMNQUVXZ"


# ---- small helpers ----------------------------------------------------------
def num(text):
    """'3,615.00C' -> 3615.0, '72.20s' -> 72.2, '53.61%' -> 53.61, 'N/A' -> None."""
    if text is None:
        return None
    t = str(text).strip().replace(",", "").replace("%", "").replace("+", "")
    t = t.rstrip("sCP")
    if t in ("", "N/A", "unch", "-"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def b76_price(F, K, T, vol, is_call):
    if T <= 0 or vol <= 0:
        return max(F - K, 0.0) if is_call else max(K - F, 0.0)
    sd = vol * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if is_call:
        return F * norm_cdf(d1) - K * norm_cdf(d2)
    return K * norm_cdf(-d2) - F * norm_cdf(-d1)


def b76_greeks(F, K, T, vol, is_call):
    """Delta, gamma, theta (per calendar day), vega (per 1 IV point). Rates ignored."""
    sd = vol * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sd * sd) / sd
    pdf = norm_pdf(d1)
    delta = norm_cdf(d1) if is_call else norm_cdf(d1) - 1.0
    gamma = pdf / (F * sd)
    theta = -(F * pdf * vol) / (2.0 * math.sqrt(T)) / 365.0
    vega = F * pdf * math.sqrt(T) / 100.0
    return delta, gamma, theta, vega


def implied_vol(price, F, K, T, is_call):
    intrinsic = max(F - K, 0.0) if is_call else max(K - F, 0.0)
    if price is None or T <= 0 or price <= intrinsic + 0.01:
        return None
    lo, hi = 0.005, 5.0
    if b76_price(F, K, T, hi, is_call) < price:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if b76_price(F, K, T, mid, is_call) > price:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


# ---- reading Barchart files -------------------------------------------------
@dataclass
class Option:
    strike: float
    is_call: bool
    latest: float | None = None
    bid: float | None = None
    ask: float | None = None
    oi: float = 0.0
    last_trade: str = ""
    # filled in later
    fresh: bool = False
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    skew: float | None = None

    @property
    def mid(self):
        if self.bid and self.ask and self.bid > 0 and self.ask >= self.bid:
            return 0.5 * (self.bid + self.ask)
        return None

    @property
    def side(self):
        return "Call" if self.is_call else "Put"


@dataclass
class Chain:
    path: str
    downloaded_ct: datetime
    tz_label: str                 # CST or CDT
    expiry: datetime | None       # expiry date (12:30 CT)
    contract: str                 # e.g. gcg27
    has_bidask: bool
    options: list = field(default_factory=list)
    kind: str = "prices"          # "prices" (bid/ask, open interest) or "greeks" (Barchart's Greeks)

    @property
    def name(self):
        return os.path.basename(self.path)


FOOTER_RE = re.compile(r"as of (\d\d)-(\d\d)-(\d{4}) (\d\d):(\d\d)(am|pm) (C[SD]T)", re.I)
EXPIRY_RE = re.compile(r"exp-(\d\d)_(\d\d)_(\d\d)")
CONTRACT_RE = re.compile(r"\b((?:gc|nq|es)[fghjkmnquvxz]\d\d)", re.I)


def market_of(contract):
    return contract[:2] if contract[:2] in ("nq", "es") else "gc"


def read_chain(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise ValueError(f"{path}: empty file")
    footer = next((" ".join(r) for r in reversed(rows) if r and "Downloaded" in " ".join(r)), "")
    m = FOOTER_RE.search(footer)
    if not m:
        raise ValueError(f"{path}: no 'Downloaded from Barchart.com as of ...' line")
    mo, d, y, hh, mm, ampm, tz = m.groups()
    hour = int(hh) % 12 + (12 if ampm.lower() == "pm" else 0)
    downloaded = datetime(int(y), int(mo), int(d), hour, int(mm))
    base = os.path.basename(path)
    cm = CONTRACT_RE.search(base)
    contract = cm.group(1).lower() if cm else "gc"
    em = EXPIRY_RE.search(base)
    expiry = None
    if em:
        emo, ed, ey = em.groups()
        expiry = datetime(2000 + int(ey), int(emo), int(ed)) + timedelta(
            hours=MARKETS[market_of(contract)]["expiry_ct"])

    header = rows[0]
    body = [r for r in rows[1:] if r and "Downloaded" not in " ".join(r)]
    chain = Chain(path, downloaded, tz.upper(), expiry, contract, "Bid" in header)

    if "IV" in header and "Delta" in header:         # Volatility & Greeks view
        chain.kind = "greeks"
        if header[0] == "Strike":                    # stacked
            col = {h: i for i, h in enumerate(header)}
            for r in body:
                k = num(r[col["Strike"]])
                if k is not None:
                    chain.options.append(greeks_option(k, r[col["Type"]], r, col))
        else:                                        # side-by-side
            s = header.index("Strike")
            left = {h: i for i, h in enumerate(header[:s])}
            right = {h: s + 1 + i for i, h in enumerate(header[s + 1:])}
            for r in body:
                k = num(r[s])
                if k is not None:
                    chain.options.append(greeks_option(k, "Call", r, left))
                    chain.options.append(greeks_option(k, "Put", r, right))
        return chain

    if header[0] == "Strike":                       # stacked view
        col = {h: i for i, h in enumerate(header)}
        for r in body:
            k = num(r[col["Strike"]])
            if k is None:
                continue
            typ = r[col["Type"]] if "Type" in col else r[0][-1]
            chain.options.append(Option(
                strike=k, is_call=typ.lower().startswith("c"),
                latest=num(r[col["Latest"]]) if "Latest" in col else None,
                bid=num(r[col["Bid"]]) if "Bid" in col else None,
                ask=num(r[col["Ask"]]) if "Ask" in col else None,
                oi=num(r[col["Open Int"]]) or 0.0 if "Open Int" in col else 0.0,
                last_trade=r[col["Last Trade"]] if "Last Trade" in col else ""))
    elif "Strike" in header:                         # side-by-side view
        s = header.index("Strike")
        left = {h: i for i, h in enumerate(header[:s])}
        right = {h: s + 1 + i for i, h in enumerate(header[s + 1:])}
        for r in body:
            k = num(r[s])
            if k is None:
                continue
            for cols, is_call in ((left, True), (right, False)):
                chain.options.append(Option(
                    strike=k, is_call=is_call,
                    latest=num(r[cols["Latest"]]) if "Latest" in cols else None,
                    bid=num(r[cols["Bid"]]) if "Bid" in cols else None,
                    ask=num(r[cols["Ask"]]) if "Ask" in cols else None,
                    oi=(num(r[cols["Open Int"]]) or 0.0) if "Open Int" in cols else 0.0,
                    last_trade=r[cols["Last Trade"]] if "Last Trade" in cols else ""))
    return chain


def greeks_option(strike, typ, row, cols):
    """One option from Barchart's Greeks view, using Barchart's own numbers."""
    def val(name):
        return num(row[cols[name]]) if name in cols else None
    iv, skew = val("IV"), val("IV Skew")
    return Option(strike=strike, is_call=typ.lower().startswith("c"), latest=val("Latest"),
                  last_trade=row[cols["Last Trade"]] if "Last Trade" in cols else "",
                  iv=iv / 100 if iv else None, delta=val("Delta"), gamma=val("Gamma"),
                  theta=val("Theta"), vega=val("Vega"),
                  skew=skew / 100 if skew is not None else None)


def mark_fresh(chain):
    for o in chain.options:
        lt = last_trade_time(o.last_trade, chain.downloaded_ct)
        o.fresh = lt is not None and chain.downloaded_ct - lt <= timedelta(hours=FRESH_HOURS)


def futures_from_delta(chain):
    """Rough futures price: where Barchart's call delta crosses 0.5 (used only without bid/ask)."""
    calls = sorted((o.strike, o.delta) for o in chain.options
                   if o.is_call and o.iv and o.delta is not None)
    for (k1, d1), (k2, d2) in zip(calls, calls[1:]):
        if d1 >= 0.5 >= d2 and d1 != d2:
            return k1 + (d1 - 0.5) / (d1 - d2) * (k2 - k1)
    return None


def barchart_atm_iv(chain, F):
    with_iv = [o for o in chain.options if o.iv]
    if not with_iv:
        return None
    k = min({o.strike for o in with_iv}, key=lambda k: abs(k - F))
    return statistics.mean(o.iv for o in with_iv if o.strike == k)


def last_trade_time(text, downloaded):
    """'02:02 CT' -> datetime on the right day; '12/18/26' -> that date (stale)."""
    t = (text or "").strip()
    m = re.match(r"(\d\d):(\d\d)", t)
    if m:
        when = downloaded.replace(hour=int(m.group(1)), minute=int(m.group(2)))
        if when > downloaded:          # e.g. 18:46 seen at 02:41 -> previous evening
            when -= timedelta(days=1)
        return when
    m = re.match(r"(\d\d)/(\d\d)/(\d\d)", t)
    if m:
        return datetime(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return None


# ---- the analysis -----------------------------------------------------------
def futures_from_parity(chain):
    """F = K + call mid - put mid, median over the 5 most at-the-money strikes."""
    calls = {o.strike: o for o in chain.options if o.is_call and o.mid}
    puts = {o.strike: o for o in chain.options if not o.is_call and o.mid}
    pairs = [(abs(calls[k].mid - puts[k].mid), k + calls[k].mid - puts[k].mid)
             for k in calls if k in puts]
    if not pairs:
        return None
    pairs.sort()
    return statistics.median(f for _, f in pairs[:5])


def years_to_expiry(chain):
    if not chain.expiry:
        return None
    return (chain.expiry - chain.downloaded_ct).total_seconds() / (365.0 * 86400)


def add_greeks(chain, F, T):
    for o in chain.options:
        o.iv = implied_vol(o.mid, F, o.strike, T, o.is_call)
        if o.iv:
            o.delta, o.gamma, o.theta, o.vega = b76_greeks(F, o.strike, T, o.iv, o.is_call)
    mark_fresh(chain)
    # ATM IV = average IV at the strike closest to F
    with_iv = [o for o in chain.options if o.iv]
    if not with_iv:
        return None
    k_atm = min({o.strike for o in with_iv}, key=lambda k: abs(k - F))
    atm_iv = statistics.mean(o.iv for o in with_iv if o.strike == k_atm)
    for o in with_iv:
        o.skew = o.iv - atm_iv
    return atm_iv


def why_rejected(o):
    if not o.iv:
        return "no IV (no bid/ask or below intrinsic)"
    if o.iv < MIN_IV:
        return "IV under 10%"
    if not o.fresh:
        return f"last trade '{o.last_trade}' older than {FRESH_HOURS} h"
    if o.is_call and o.delta <= 0.5:
        return "call delta not above 0.5"
    if not o.is_call and o.delta >= -0.5:
        return "put delta not below -0.5"
    if o.is_call and o.skew <= 0:
        return "IV skew not positive (Buying needs +)"
    if not o.is_call and o.skew >= 0:
        return "IV skew not negative (Selling needs -)"
    return ""


def pick_strike(chain):
    passed = [o for o in chain.options if not why_rejected(o)]
    if not passed:
        return None, passed
    return max(passed, key=lambda o: o.gamma), passed


def iv_setup(atm_iv, history_path, override=None):
    """Low IV -> Reversal, High IV -> Break Out, judged against your own IV history."""
    if override:
        return override, "set by you (--setup)"
    if atm_iv is None:
        return "Unknown", "no ATM IV"
    hist = []
    if os.path.exists(history_path):
        with open(history_path, newline="") as fh:
            hist = [float(r["atm_iv"]) for r in csv.DictReader(fh) if r.get("atm_iv")]
    hist = hist[-20:]
    if len(hist) < IV_HISTORY_MIN:
        return "Unknown", f"need {IV_HISTORY_MIN} days of IV history, have {len(hist)}"
    med = statistics.median(hist)
    if atm_iv < med:
        return "Reversal", f"ATM IV {atm_iv:.1%} below 20-day median {med:.1%} (Low IV)"
    return "Break Out", f"ATM IV {atm_iv:.1%} above 20-day median {med:.1%} (High IV)"


def dealer_map(oi, F, sweep=20):
    """oi: {strike: [call_oi, put_oi]} summed over all files. Returns {level#: strike}."""
    ks = sorted(oi)
    above = [k for k in ks if k > F]
    below = [k for k in ks if k <= F]
    if not above or not below:
        return {}
    tot = lambda k: oi[k][0] + oi[k][1]
    L3 = max(above, key=lambda k: (oi[k][0], -k))
    mid_up = [k for k in above if k < L3]
    if mid_up:
        L1 = max(mid_up, key=lambda k: (tot(k), -k))
    else:
        # the biggest call strike is the first one above price: it is the wall (1),
        # and the ceiling (3) is the next call-heavy strike above it
        L1 = L3
        higher = [k for k in above if k > L1]
        if higher:
            L3 = max(higher, key=lambda k: (oi[k][0], tot(k), -k))
    gate = [k for k in above if L1 < k < L3 and oi[k][0] > oi[k][1]]
    between = [k for k in above if L1 < k < L3]
    if gate:
        L2 = gate[0]
    elif between:            # no call-heavy strike: use the busiest strike in between
        L2 = max(between, key=lambda k: (tot(k), -k))
    else:
        L2 = L3
    L5 = max(below, key=lambda k: (oi[k][1], k))
    mid_dn = [k for k in below if k > L5]
    L4 = max(mid_dn, key=lambda k: (tot(k), k)) if mid_dn else below[-1]
    under = [k for k in below if k < L5 and oi[k][1] > 0]
    w = sum(oi[k][1] for k in under)
    L6 = round(sum(k * oi[k][1] for k in under) / w) if w else L5 - sweep
    return {3: L3, 2: L2, 1: L1, 4: L4, 5: L5, 6: L6}


def spot_from_twelvedata(symbol="XAU/USD"):
    key = os.environ.get("TWELVEDATA_API_KEY")
    if not key or not symbol:
        return None
    url = f"https://api.twelvedata.com/price?symbol={symbol}&apikey={key}"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return float(json.load(r)["price"])
    except Exception as e:  # noqa: BLE001 - any failure just means "no spot"
        print(f"  (Twelve Data price failed: {e})")
        return None


def ct_to_perth(dt_ct, tz_label):
    return dt_ct + timedelta(hours=(6 if tz_label == "CST" else 5) + 8)


def session_of(dt_ct):
    return "London" if dt_ct.hour < 5 else "NY"


def nt_instrument(contract, micro=True):
    """gcg27 -> 'MGC 02-27', nqh27 -> 'MNQ 03-27'."""
    m = re.match(r"(gc|nq|es)([a-z])(\d\d)", contract)
    if not m:
        return None
    cfg = MARKETS[m.group(1)]
    month = MONTH_CODES.index(m.group(2).upper()) + 1
    return f"{cfg['micro'] if micro else cfg['full']} {month:02d}-{m.group(3)}"


# ---- outputs ----------------------------------------------------------------
def append_csv(path, header, row):
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(header)
        w.writerow(row)


def draw_chart(path, title, levels, gap, trade, spot, ylabel="XAUUSD"):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("  (matplotlib not installed - no chart. Run: pip install matplotlib)")
        return None
    fig, ax = plt.subplots(figsize=(9, 6), dpi=110)
    colours = {3: "#b23b3b", 2: "#d98b2b", 1: "#c0504d", 4: "#2e8b57", 5: "#1f6f8b", 6: "#6a5acd"}
    for n, k in levels.items():
        y = k - gap
        ax.axhline(y, color=colours[n], lw=2 if n in (1, 4) else 1.3,
                   ls="--" if n in (2, 6) else "-")
        ax.text(1.01, y, f"{n}  {LEVEL_NAMES[n]}  {y:,.0f}", transform=ax.get_yaxis_transform(),
                va="center", fontsize=8, color=colours[n])
    if trade:
        for lbl, y, c in (("Entry", trade["entry"], "black"), ("Stop", trade["stop"], "red"),
                          ("Target", trade["target"], "green")):
            ax.axhline(y, color=c, lw=1, ls=":")
            ax.text(0.01, y, f"{lbl} {y:,.1f}", transform=ax.get_yaxis_transform(),
                    va="bottom", fontsize=8, color=c)
    if spot:
        ax.axhline(spot, color="grey", lw=0.8)
        ax.text(0.5, spot, f"price {spot:,.1f}", transform=ax.get_yaxis_transform(),
                va="bottom", ha="center", fontsize=8, color="grey")
    ys = [k - gap for k in levels.values()] + ([spot] if spot else [])
    if trade:
        ys += [trade["stop"], trade["target"]]
    pad = max(8, (max(ys) - min(ys)) * 0.08)
    ax.set_ylim(min(ys) - pad, max(ys) + pad)
    ax.set_xticks([])
    ax.set_title(title, fontsize=10)
    ax.set_ylabel(ylabel)
    fig.subplots_adjust(right=0.62)
    fig.savefig(path)
    plt.close(fig)
    return path


def plan_trade(pick, setup, levels, gap, stop_pts=None, target_pts=None):
    """Reversal (or unknown): limit order at the strike's level.
    Break Out: stop-entry order through level 2 (buy) or level 5 (sell) of the dealer map."""
    g = gap or 0.0
    stop_pts = STOP_PTS if stop_pts is None else stop_pts
    target_pts = TARGET_PTS if target_pts is None else target_pts
    sgn = 1 if pick.is_call else -1
    if setup == "Break Out":
        if not levels:
            return None
        k = levels[2] if pick.is_call else levels[5]
        order = "BUY STOP" if pick.is_call else "SELL STOP"
        why = (f"breakout {'above level 2' if pick.is_call else 'below level 5'} "
               f"({LEVEL_NAMES[2] if pick.is_call else LEVEL_NAMES[5]}) at strike {k:,.0f}")
    else:
        k = pick.strike
        order = "BUY LIMIT" if pick.is_call else "SELL LIMIT"
        why = f"strike {k:,.0f} - gap {g:.1f}"
    entry = k - g
    return {"order": order, "futures": k, "why": why, "entry": round(entry, 1),
            "stop": round(entry - sgn * stop_pts, 1), "target": round(entry + sgn * target_pts, 1)}


def write_oif(folder, account, instrument, action, price, atm, stop_entry=False):
    os.makedirs(folder, exist_ok=True)
    if stop_entry:
        line = f"PLACE;{account};{instrument};{action};1;STOPMARKET;0;{price:.1f};DAY;;;{atm};"
    else:
        line = f"PLACE;{account};{instrument};{action};1;LIMIT;{price:.1f};0;DAY;;;{atm};"
    path = os.path.join(folder, f"oif_goldmap_{int(time.time())}.txt")
    with open(path, "w") as fh:
        fh.write(line + "\n")
    return path, line


# ---- main -------------------------------------------------------------------
def find_downloads(folder, hours=4):
    cutoff = time.time() - hours * 3600
    files = [p for pat in ("gc*.csv", "nq*.csv", "es*.csv") for p in glob.glob(os.path.join(folder, pat))
             if os.path.getmtime(p) >= cutoff]
    return sorted(files, key=os.path.getmtime)


def run(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="Barchart CSV files")
    ap.add_argument("--downloads", action="store_true",
                    help="use gc*/nq*.csv files saved to your Downloads folder in the last 4 hours")
    ap.add_argument("--market", choices=["gold", "nq", "es"], help="which market (needed if both are in the files)")
    ap.add_argument("--spot", type=float, help="broker price (XAUUSD or NAS100) at download time")
    ap.add_argument("--gap", type=float, help="futures minus spot, if you know it")
    ap.add_argument("--setup", choices=["Reversal", "Break Out"], help="override Low/High IV setup")
    ap.add_argument("--session", choices=["London", "NY"], help="override session label")
    ap.add_argument("--out", default=os.path.join(HERE, "output"), help="output folder")
    ap.add_argument("--nt", action="store_true", help="write a NinjaTrader 8 order file")
    ap.add_argument("--nt-account", default="Sim101")
    ap.add_argument("--nt-atm", help="NinjaTrader ATM template (default Gold10x15 / NQ60x90)")
    ap.add_argument("--nt-folder", default=os.path.join(os.path.expanduser("~"),
                                                         "Documents", "NinjaTrader 8", "incoming"))
    a = ap.parse_args(argv)

    files = list(a.files)
    if a.downloads:
        files += find_downloads(os.path.join(os.path.expanduser("~"), "Downloads"))
    if not files:
        print("No Barchart CSV files found. Download them first (see README).")
        return 1

    chains = []
    for p in files:
        try:
            chains.append(read_chain(p))
        except Exception as e:  # noqa: BLE001
            print(f"Skipping {os.path.basename(p)}: {e}")
    present = sorted({market_of(c.contract) for c in chains})
    if a.market:
        mkt = {"gold": "gc", "nq": "nq", "es": "es"}[a.market]
    elif len(present) == 1:
        mkt = present[0]
    else:
        print("Files for more than one market found - run again with --market gold, nq or es.")
        return 1
    cfg = MARKETS[mkt]
    chains = [c for c in chains if market_of(c.contract) == mkt]
    out_dir = os.path.join(a.out, cfg["name"])
    def live(c):  # expires after today
        return c.expiry and c.expiry.date() > c.downloaded_ct.date()

    # strike: Barchart's Greeks file (your book's method), nearest live expiry
    greeks = [c for c in chains if c.kind == "greeks" and live(c)]
    gfile = min(greeks, key=lambda c: c.expiry) if greeks else None
    # futures price and gap: the stacked Options Prices file (bid/ask), same expiry if possible
    prices = [c for c in chains if c.kind == "prices" and c.has_bidask and live(c)]
    if gfile:
        prices.sort(key=lambda c: (c.expiry != gfile.expiry, c.expiry))
    else:
        prices.sort(key=lambda c: c.expiry)
    pfile = prices[0] if prices else None
    if not gfile and not pfile:
        print("Need, for an expiry after today: the 'Volatility & Greeks' CSV (picks the strike)\n"
              "and the 'Options Prices' CSV in the STACKED view with Bid/Ask (gap + dealer map).")
        return 1
    main = gfile or pfile
    T = years_to_expiry(main)

    F, f_how = None, ""
    if pfile:
        F, f_how = futures_from_parity(pfile), "from bid/ask"
        own_atm = add_greeks(pfile, F, years_to_expiry(pfile)) if F else None
    if F is None and gfile:
        F, f_how = futures_from_delta(gfile), "rough, from delta 0.5 - send Options Prices for accuracy"
        own_atm = None
    if F is None:
        print("Could not work out the futures price.")
        return 1

    method = "Barchart's Greeks (your book)"
    if gfile:
        mark_fresh(gfile)
        pick, passed = pick_strike(gfile)
        atm_iv = own_atm or barchart_atm_iv(gfile, F)
    else:
        method = "script's own Greeks (no Greeks file - skew test is weak, expect mixed signals)"
        pick, passed = pick_strike(pfile)
        atm_iv = own_atm

    perth = ct_to_perth(main.downloaded_ct, main.tz_label)
    session = a.session or session_of(main.downloaded_ct)
    spot = a.spot
    if spot is None and a.gap is None:
        spot = spot_from_twelvedata(cfg["twelvedata"])
        if spot and (datetime.now(timezone.utc).replace(tzinfo=None) - (main.downloaded_ct + timedelta(
                hours=6 if main.tz_label == "CST" else 5))) > timedelta(minutes=10):
            print("  Warning: spot is the price NOW, but the CSV is more than 10 min old -> gap may be off.")
    gap = a.gap if a.gap is not None else (F - spot if spot else None)

    hist_path = os.path.join(out_dir, "iv_history.csv")
    setup, setup_why = iv_setup(atm_iv, hist_path, a.setup)

    # dealer map from open interest of every file for this contract
    oi = {}
    for c in chains:
        if c.contract != main.contract or c.kind != "prices":
            continue
        for o in c.options:
            oi.setdefault(o.strike, [0.0, 0.0])[0 if o.is_call else 1] += o.oi
    levels = dealer_map(oi, F, cfg["sweep"]) if sum(c + p for c, p in oi.values()) else {}
    if not levels:
        print("(No open interest file -> no dealer map. Send Options Prices, Stacked view.)")

    # ---- print ----
    line = "=" * 64
    print(line)
    print(f"{cfg['name'].upper()}  {main.contract.upper()}  {session} check   "
          f"{perth:%a %d %b %H:%M} Perth  ({main.downloaded_ct:%H:%M} {main.tz_label})")
    print(f"Strike from: {method}")
    for c in (gfile, pfile):
        if c:
            print(f"  file: {c.name}")
    print(f"Expiry {main.expiry:%a %d %b}   time left {T * 365:.2f} days")
    print(f"Futures ({f_how}) {F:,.1f}" + (f"   Spot {spot:,.1f}" if spot else "")
          + (f"   GAP {gap:,.1f}" if gap is not None else "   GAP unknown -> futures levels only"))
    print(f"ATM IV {atm_iv or 0:.1%}   Setup: {setup}  ({setup_why})")
    print(line)

    trade = None
    if pick:
        direction = "Buying (Call side)" if pick.is_call else "Selling (Put side)"
        trade = plan_trade(pick, setup, levels, gap, cfg["stop"], cfg["target"])
        print(f"ONE STRIKE: {pick.strike:,.0f} {pick.side}  ->  {direction}")
        print(f"  delta {pick.delta:+.3f}  gamma {pick.gamma:.4f}  theta {pick.theta:.2f}  "
              f"vega {pick.vega:.3f}  IV {pick.iv:.1%}  skew {pick.skew:+.1%}  last {pick.last_trade}")
        where = cfg["spot"] if gap is not None else "FUTURES (no gap known)"
        if trade:
            print(f"{setup.upper() if setup != 'Unknown' else 'REVERSAL (setup unknown)'} "
                  f"-> ONE LEVEL ({where}): {trade['why']} = {trade['entry']:,.1f}")
            print(f"  {trade['order']} {trade['entry']:,.1f}   STOP LOSS {trade['stop']:,.1f}   "
                  f"TARGET {trade['target']:,.1f}   (1.5R: +$300 / -$200)")
            if trade["order"].endswith("STOP"):
                print("  Stop entry: fills only if price BREAKS through the level. Intraday only.")
        else:
            print("Break Out day but no dealer map -> send Options Prices (Stacked) for the levels.")
        if {o.is_call for o in passed} == {True, False}:
            print("  NOTE: both call and put strikes pass -> mixed signal, consider skipping.")
        others = sorted(passed, key=lambda o: -o.gamma)[1:4]
        if others:
            print("  runners-up: " + ", ".join(f"{o.strike:,.0f}{o.side[0]} g{o.gamma:.4f}" for o in others))
    else:
        print("NO STRIKE passes the checklist -> no trade this session.")
    near = sorted((o for o in main.options if o.iv), key=lambda o: abs(o.strike - F))[:8]
    print("\nWhy nearby strikes failed:")
    for o in sorted(near, key=lambda o: (o.strike, o.is_call)):
        r = why_rejected(o)
        if r:
            print(f"  {o.strike:,.0f} {o.side:4}  {r}")

    if levels:
        print("\nDEALER MAP" + (f" (chart level = strike - {gap:.1f})" if gap is not None else " (futures)"))
        for n in (3, 2, 1, 4, 5, 6):
            k = levels[n]
            chart = f"{k - gap:,.0f}" if gap is not None else "-"
            if k in oi:
                info = f"calls {oi[k][0]:>4.0f} puts {oi[k][1]:>4.0f}"
            else:
                info = "put cluster below 5"
            print(f"  {n}  {LEVEL_NAMES[n]:<48} strike {k:,.0f}  {info:<22} -> {chart}")
        print("  Sell limit at 1, buy limit at 4 (or 6 after a sweep below 5). 2 = switch:"
              " above it, stop selling. Only take the side the checklist passed.")
    print(line)

    # ---- save ----
    os.makedirs(out_dir, exist_ok=True)
    stamp = f"{perth:%Y-%m-%d}_{session}"
    if atm_iv:
        append_csv(hist_path, ["date", "session", "atm_iv", "futures"],
                   [f"{perth:%Y-%m-%d}", session, f"{atm_iv:.4f}", f"{F:.1f}"])
    if pick and trade:
        append_csv(os.path.join(out_dir, "journal.csv"),
                   ["Date", "Session", "Setup", "Direction", "Checklist passed?", "Entry", "Stop loss",
                    "Target", "Futures price", "Spot", "Gap", "Strike", "Delta", "Gamma", "Theta",
                    "Vega", "IV", "IV skew", "Notes"],
                   [f"{perth:%Y-%m-%d}", session, setup,
                    "Buying (Call side)" if pick.is_call else "Selling (Put side)", "Yes",
                    trade["entry"], trade["stop"], trade["target"], f"{F:.1f}",
                    f"{spot:.1f}" if spot else "", f"{gap:.1f}" if gap is not None else "",
                    f"{pick.strike:.0f}", f"{pick.delta:.4f}", f"{pick.gamma:.4f}",
                    f"{pick.theta:.2f}", f"{pick.vega:.4f}", f"{pick.iv:.4f}", f"{pick.skew:.4f}",
                    f"goldmap, {trade['order']}, {main.name}"])
    if levels:
        for n in (3, 2, 1, 4, 5, 6):
            k = levels[n]
            append_csv(os.path.join(out_dir, "dealer_maps.csv"),
                       ["Date", "Session", "#", "Level", "Strike", "Calls OI", "Puts OI", "Gap",
                        f"Chart level ({cfg['spot']})"],
                       [f"{perth:%Y-%m-%d}", session, n, LEVEL_NAMES[n], f"{k:.0f}",
                        f"{oi.get(k, [0, 0])[0]:.0f}", f"{oi.get(k, [0, 0])[1]:.0f}",
                        f"{gap:.1f}" if gap is not None else "",
                        f"{k - gap:.1f}" if gap is not None else ""])
        png = draw_chart(os.path.join(out_dir, f"{cfg['name']}_map_{stamp}.png"),
                         f"{cfg['name'].upper()} dealer map - {session} {perth:%a %d %b %Y} (gap {gap or 0:.1f})",
                         levels, gap or 0.0, trade, spot, cfg["spot"])
        if png:
            print(f"Chart: {png}")
    print(f"Saved: {os.path.join(out_dir, 'journal.csv')} and dealer_maps.csv")

    if a.nt and pick and trade:
        inst = nt_instrument(main.contract)
        if not a.nt_account.lower().startswith("sim"):
            print(f"NinjaTrader: account '{a.nt_account}' is not a Sim account - order file NOT written.")
        elif inst:
            # futures account: the strike itself is the level, no gap
            path, oif = write_oif(a.nt_folder, a.nt_account, inst,
                                  "BUY" if pick.is_call else "SELL", trade["futures"], a.nt_atm or cfg["atm"],
                                  stop_entry=trade["order"].endswith("STOP"))
            print(f"NinjaTrader order: {oif}\n  -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
