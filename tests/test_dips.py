"""Dips from Blizzard's hourly snapshots (ahtool/dips.py). Run: python tests/test_dips.py"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import bnet, db, dips, market, server  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)
    else:
        print("PASS", msg)


H = 3600
now = int(time.time()) // H * H
path = os.path.join(tempfile.mkdtemp(), "t.db")
conn = db.connect(path)
market.ensure_schema(conn)
bnet.ensure_schema(conn)
N = 150  # hours of snapshots
R = "PvP Alliance"
DIP, FALL, CHEAP, UNSOLD, NEW, FLAT = 1, 2, 3, 4, 5, 6


def price(iid, h):
    """h: hours before the newest snapshot (0)."""
    if iid == DIP:  # an earlier dip 40 hours ago that came back after 3 hours, and one now
        return 700 if h == 0 or 38 <= h <= 40 else 1000
    if iid == FALL:  # sinking for days, then the dip
        return 500 if h == 0 else 800 if h <= 24 else 1000 if h <= 47 else 1200
    if iid == CHEAP:  # only 10 % down
        return 900 if h == 0 else 1000
    if iid == UNSOLD:
        return 100 if h == 0 else 1000
    if iid == NEW:  # listed for ten hours only
        return (100 if h == 0 else 1000) if h <= 10 else None
    return 1000


with conn:
    conn.executemany("INSERT OR REPLACE INTO items(id, name, quality) VALUES(?,?,1)",
                     [(i, "Item %d" % i) for i in range(1, 7)])
    conn.execute("INSERT INTO ingests(ts, realm, items, changed) VALUES(?,?,6,6)", (now, R))
    conn.execute("INSERT INTO price_current VALUES(?,1,700,30,0,?)", (R, now))
    for k in range(N):
        h = N - 1 - k
        sid = conn.execute("INSERT INTO bnet_ah_snapshots(ts, realm, faction, house, last_modified, auctions, units, "
                           "items) VALUES(?, 'PvP', 'Alliance', 110, NULL, 5, 5, 5)", (now - h * H,)).lastrowid
        for i in range(1, 7):
            if price(i, h):
                conn.execute("INSERT INTO bnet_ah_items VALUES(?,?,2,30,?,?)", (sid, i, price(i, h), 1000))
        if h < 24:
            for i in (DIP, FALL, CHEAP):
                conn.execute("INSERT INTO bnet_ah_sales VALUES(?,?,?,?,1,?,'sold')", (sid, sid - 1, now, i, 700))
            conn.execute("INSERT INTO bnet_ah_sales VALUES(?,?,?,?,9,5000,'sold')", (sid, sid - 1, now, UNSOLD))
            conn.execute("INSERT INTO bnet_ah_sales VALUES(?,?,?,?,9,900,'expired')", (sid, sid - 1, now, UNSOLD))
    last = sid
    conn.execute("INSERT INTO bnet_ah_ids_of VALUES(110, ?, ?)", (last, now))
    conn.executemany("INSERT INTO bnet_ah_ids VALUES(110,?,?,?,?,4)", [
        (1, DIP, 20, 700), (2, DIP, 10, 790), (3, DIP, 50, 900), (4, DIP, 5, 0),
        (5, FALL, 5, 500), (6, UNSOLD, 5, 100), (7, NEW, 5, 100), (8, CHEAP, 5, 900)])

res = dips.dips(conn, {}, R, 0.2)
got = {d["item_id"]: d for d in res["items"]}
check(res["available"] and res["snapshots"] == 72 and res["ts"] == now, "72 hours of snapshots %s" % res["snapshots"])
check(set(got) == {DIP, FALL}, "the dips; not 10 %% down, never sold near its price, or new: %s" % sorted(got))
d = got[DIP]
check((d["usual"], d["price"], d["drop"]) == (1000, 700, 0.3), "against the median of 72 hours %s" % d)
check((d["units"], d["cost"]) == (30, 20 * 700 + 10 * 790), "units at or below 80 %% of it, a bid-only one left out %s" % d)
check(d["sold_day"] == 24 and d["gain"] == 20 * 250 + 4 * 160, "gain: cheapest first, no more than a day's sales %s" % d)
check((d["past"], d["recovered"]) == (1, 1), "one earlier dip, back within a day %s" % d)
check(not d["falling"] and got[FALL]["falling"], "falling before the dip is marked")
check(res["items"][0]["item_id"] == DIP, "best gain first")
check(CHEAP in {x["item_id"] for x in dips.dips(conn, {}, R, 0.1)["items"]}, "a lower drop shows more")
check(CHEAP not in {x["item_id"] for x in dips.dips(conn, {"ah_cut": 0.15}, R, 0.1)["items"]}, "no profit after the cut: left out")
check(dips.dips(conn, {}, "PvP Horde", 0.2)["available"] is False, "a house without snapshots")
check(dips.step("0.22") == 0.2 and dips.step(9) == 0.5, "drops go in steps")

flat = [(i * H, 100) for i in range(100)]
check(dips.past_dips(flat, 0.2) == (0, 0), "a flat price has no dips")
gone = flat + [((100 + i) * H, 50) for i in range(30)]
check(dips.past_dips(gone, 0.2) == (1, 0), "a price that stays down: a dip that never came back")
check(dips.past_dips(flat + [(100 * H, 50)], 0.2) == (0, 0), "a dip whose next day is unknown is not counted")
check(dips.past_dips([], 0.2) == (0, 0), "no prices")
conn.close()

# ---- HTTP, web version: shared answer + the visitor's own reagents
webdir = tempfile.mkdtemp()
with open(os.path.join(webdir, "index.html"), "w", encoding="utf-8") as f:
    f.write("<!doctype html><html><head><title>t</title></head><body>X</body></html>")
conn = db.connect(path)
with conn:
    conn.execute("INSERT INTO recipes VALUES(900, 4, 6, 1, 1, 50, 100)")
    conn.execute("INSERT INTO recipe_reagents VALUES(900, ?, 2)", (DIP,))
conn.close()
srv = server.make_server({"web": True}, lambda: db.connect(path), port=0, web_dir=webdir, web=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % srv.server_address[1]


def call(p, state=None):
    data = None if state is None else json.dumps({"m": "GET", "p": p, "s": state}).encode()
    req = urllib.request.Request(base + (p if data is None else "/api/x"), data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


P = "/api/dips?realm=PvP%20Alliance"
st, r = call(P)
check(st == 200 and [d["item_id"] for d in r["items"]] == [DIP, FALL] and r["total"] == 2, "GET /api/dips %s" % st)
check(not any(d["for_my_crafts"] for d in r["items"]), "no professions: no reagents of yours")
st, r = call(P, {"professions": {"4": 300}})
mine = {d["item_id"]: d["for_my_crafts"] for d in (r or {}).get("r", {}).get("items", [])}
check(mine == {DIP: True, FALL: False}, "a visitor's own professions mark the reagents %s" % mine)
st, r = call(P)
check(not any(d["for_my_crafts"] for d in r["items"]), "and never reach another visitor's answer")
check(call(P + "&drop=abc")[0] == 400 and call(P + "&drop=nan")[0] == 400, "a bad drop answers 400")
srv.shutdown()
print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
