"""Dips (web version, `#/dips`): items whose lowest price fell well below what it was the last days, from Blizzard's
hourly snapshots (bnet.py).

    dips(conn, cfg, realm=None, drop=0.2) -> dict

Deals compare with the median of the daily lowest price over 14 days; a dip compares with the last 72 hours, so an
item that has become cheaper for good soon stops being one. Per item:

* usual: median of the hourly lowest price over the 72 hours before the newest snapshot
* units / cost: what the newest snapshot has at or below usual x (1 - drop), all auctions, not just the cheapest
* sold_day: units sold in the last 24 hours at up to SOLD_MAX x usual (an estimate, see bnet.diff_auctions)
* gain: profit after the AH cut of buying those units, cheapest first, and selling them at the usual price - but never
  more units than are sold in a day
* past / recovered: earlier dips of this size in the stored snapshots (about 8 days), and how many of them were back
  at BACK x usual within 24 hours
* falling: the price was already on its way down before the dip (the last 24 hours against 48-72 hours ago)
"""
import statistics
from collections import defaultdict

from . import analytics, report

HOUR = 3600
WINDOW_H = 72         # the hours the usual price is taken from
MIN_SNAPSHOTS = 24    # fewer in the window: no usual price yet
BACK = 0.95           # recovered: back at this share of the usual price
SOLD_MAX = 1.1
FALLING = 0.9
LIMIT = 500           # the best by gain; the history is only read for these
DROPS = (0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5)  # a few steps only: each is a cached answer


def step(drop):
    """The nearest of DROPS (ValueError when it is not a number)."""
    d = float(drop)
    if d != d:
        raise ValueError("drop must be a number")
    return min(DROPS, key=lambda x: abs(x - d))


def _marks(xs):
    return ",".join("?" * len(xs))


def past_dips(series, drop):
    """series [(ts, price)], oldest first -> (dips, recovered). A dip is counted once per 24 hours, and only when the
    24 hours after it are known too."""
    n = back = 0
    k = lo = 0
    while k < len(series):
        ts, p = series[k]
        while series[lo][0] < ts - WINDOW_H * HOUR:
            lo += 1
        if series[-1][0] < ts + 24 * HOUR:
            break
        if k - lo < MIN_SNAPSHOTS or ts - series[0][0] < (WINDOW_H - 1) * HOUR:
            k += 1
            continue
        usual = statistics.median(x[1] for x in series[lo:k])
        if p > usual * (1 - drop):
            k += 1
            continue
        n += 1
        j = k + 1
        hit = False
        while j < len(series) and series[j][0] <= ts + 24 * HOUR:
            hit = hit or series[j][1] >= usual * BACK
            j += 1
        back += hit
        k = j
    return n, back


def dips(conn, cfg, realm=None, drop=0.2):
    drop = step(drop)
    cut = float(analytics._c(cfg, "ah_cut", 0.05))
    realm = analytics.get_realm(conn, realm)
    scans = report._bnet_scans(conn, cfg, realm)
    out = {"available": False, "realm": realm, "ts": scans[-1]["ts"] if scans else None, "snapshots": 0,
           "window_h": WINDOW_H, "drop": drop, "ah_cut": cut, "total": 0, "items": []}
    if not scans:
        return out
    last = scans[-1]
    hist = [s for s in scans[:-1] if s["ts"] >= last["ts"] - WINDOW_H * HOUR]
    out["snapshots"] = len(hist)
    if len(hist) < MIN_SNAPSHOTS:
        return out
    out["available"] = True

    ids = [s["id"] for s in hist]
    now = {r[0]: (r[1], r[2] or 0) for r in conn.execute(
        "SELECT item_id, min_unit, qty FROM bnet_ah_items WHERE snapshot_id=? AND min_unit>0", (last["id"],))}
    prices = defaultdict(list)
    for iid, p in conn.execute("SELECT item_id, min_unit FROM bnet_ah_items WHERE snapshot_id IN (%s) AND min_unit>0"
                               % _marks(ids), ids):
        if iid in now:
            prices[iid].append(p)
    usual = {}
    for iid, ps in prices.items():
        if len(ps) * 2 < len(ids):
            continue  # listed less than half of the time: no usual price
        u = statistics.median(ps)
        if now[iid][0] <= u * (1 - drop) and u * (1 - cut) > now[iid][0]:
            usual[iid] = u
    if not usual:
        return out

    # what can be bought now: every auction of the newest snapshot
    offers = defaultdict(list)
    house = conn.execute("SELECT house FROM bnet_ah_snapshots WHERE id=?", (last["id"],)).fetchone()[0]
    of = conn.execute("SELECT snapshot_id FROM bnet_ah_ids_of WHERE house=?", (house,)).fetchone()
    if of and of[0] == last["id"]:
        for iid, qty, unit in conn.execute("SELECT item_id, qty, unit FROM bnet_ah_ids WHERE house=? AND unit>0",
                                           (house,)):
            u = usual.get(iid)
            if u and qty and unit <= u * (1 - drop):
                offers[iid].append((unit, qty))

    day = [s["id"] for s in scans if s["ts"] > last["ts"] - 24 * HOUR]
    sold = defaultdict(int)
    for iid, n, p in conn.execute("SELECT item_id, count, unit_price FROM bnet_ah_sales WHERE scan_id IN (%s) "
                                  "AND kind='sold' AND unit_price>0" % _marks(day), day):
        u = usual.get(iid)
        if u and p <= u * SOLD_MAX:
            sold[iid] += n or 0

    # units, cost and gain of each; then the best LIMIT of them
    found = {}
    for iid in offers:
        net = usual[iid] * (1 - cut)
        left, gain, units, cost = sold.get(iid, 0), 0.0, 0, 0
        for unit, n in sorted(offers[iid]):
            units += n
            cost += unit * n
            take = min(left, n)
            if take > 0 and net > unit:
                gain += (net - unit) * take
                left -= take
        if gain >= 1:
            found[iid] = (int(round(gain)), units, cost)
    out["total"] = len(found)
    want = sorted(found, key=lambda i: (-found[i][0], i))[:LIMIT]
    meta = {}
    for k in range(0, len(want), 500):
        part = want[k:k + 500]
        for iid, name, q in conn.execute("SELECT id, name, quality FROM items WHERE id IN (%s)" % _marks(part), part):
            meta[iid] = (name, q)
    ts_of = {s["id"]: s["ts"] for s in scans}
    all_ids = [s["id"] for s in scans]
    series_sql = ("SELECT snapshot_id, min_unit FROM bnet_ah_items WHERE snapshot_id IN (%s) AND item_id=? "
                  "AND min_unit>0" % _marks(all_ids))
    for iid in want:
        u, (price, qty) = usual[iid], now[iid]
        gain, units, cost = found[iid]
        series = sorted((ts_of[s], p) for s, p in conn.execute(series_sql, all_ids + [iid]))
        n, back = past_dips(series[:-1], drop)
        t = last["ts"]
        old = [p for ts, p in series if t - 72 * HOUR <= ts < t - 48 * HOUR]
        new = [p for ts, p in series if t - 24 * HOUR <= ts < t]
        falling = bool(old and new and statistics.median(new) < FALLING * statistics.median(old))
        name, quality = meta.get(iid, (None, 1))
        out["items"].append({
            "item_id": iid, "name": name, "quality": 1 if quality is None else quality, "price": price,
            "usual": round(u, 1), "drop": round(1 - price / u, 4), "units": units, "cost": cost, "listed": qty,
            "sold_day": sold[iid], "profit": round(u * (1 - cut) - price, 1), "gain": gain,
            "past": n, "recovered": back, "falling": falling})
    return out
