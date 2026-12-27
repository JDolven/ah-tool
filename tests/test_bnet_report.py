"""Sales from Blizzard's snapshots (bnet_ah_sales) and the market report on them. Run: python tests/test_bnet_report.py"""
import email.utils
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import bnet, db, market, report  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)
    else:
        print("PASS", msg)


# ---------------------------------------------------------------- diff by auction id
ids = bnet.auction_ids(
    [{"id": 1, "item": {"id": 2592}, "buyout": 5000, "quantity": 5, "time_left": "VERY_LONG"},
     {"id": 2, "item": {"id": 2592}, "quantity": 1, "bid": 9, "time_left": "SHORT"},
     {"id": "x", "item": {"id": 2592}, "buyout": 1, "quantity": 1}],
    [{"id": 3, "item": {"id": 2589}, "quantity": 20, "unit_price": 30, "time_left": "LONG"}])
check(ids == {1: (2592, 5, 1000, 4), 2: (2592, 1, 0, 1), 3: (2589, 20, 30, 3)}, "auction ids %s" % ids)
prev = [(a,) + v for a, v in ids.items()] + [(4, 2589, 5, 31, 2)]
cur = {3: (2589, 12, 30, 3)}  # 1 and 2 gone, 3 partly bought, 4 (medium) gone
out = sorted(bnet.diff_auctions(prev, cur, 3600))
check(out == sorted([(2592, 5, 1000, "sold"), (2592, 1, 0, "expired"), (2589, 8, 30, "sold"),
                     (2589, 5, 31, "expired")]), "gone with time left = sold, could run out / no buyout = expired, "
      "fewer commodity units = sold %s" % out)


# ---------------------------------------------------------------- snapshots -> sales -> report
class Fake:
    def __init__(self):
        self.lm, self.items, self.comm = None, [], []

    def get(self, path, namespace, if_modified_since=None, timeout=120, params=None):
        if path == "/data/wow/ruleset/1":
            return 200, {"name": "PvP"}, None
        if path.endswith("/commodities"):
            return 200, {"auctions": self.comm}, self.lm
        if if_modified_since == self.lm:
            return 304, None, self.lm
        return 200, {"auctions": self.items}, self.lm


tmp = tempfile.mkdtemp()
conn = db.connect(os.path.join(tmp, "t.db"))
market.ensure_schema(conn)
bnet.ensure_schema(conn)
with conn:
    conn.execute("INSERT OR REPLACE INTO items(id, name, quality) VALUES (2589, 'Linen Cloth', 1), (2592, 'Wool Cloth', 1)")
fake = Fake()
s = bnet.settings({"bnet_client_id": "a", "bnet_client_secret": "b", "bnet_houses": "Alliance=110"})
t0 = int(time.time()) - 4 * 3600


def snapshot(i, items, comm):
    ts = t0 + i * 3600
    fake.lm = email.utils.formatdate(ts, usegmt=True)
    fake.items, fake.comm = items, comm
    return bnet.snapshot_houses(conn, fake, s, now=ts + 60)


def wool(aid, tl="VERY_LONG", buyout=5000):
    return {"id": aid, "item": {"id": 2592}, "buyout": buyout, "quantity": 5, "time_left": tl}


snapshot(0, [wool(1), wool(2), wool(3, "SHORT")], [{"id": 9, "item": {"id": 2589}, "quantity": 100, "unit_price": 30}])
check(conn.execute("SELECT COUNT(*) FROM bnet_ah_sales").fetchone()[0] == 0, "first snapshot: nothing to diff")
snapshot(1, [wool(2), wool(4)], [{"id": 9, "item": {"id": 2589}, "quantity": 60, "unit_price": 30}])
rows = sorted(tuple(r) for r in conn.execute("SELECT item_id, count, unit_price, kind FROM bnet_ah_sales"))
check(rows == [(2589, 40, 30, "sold"), (2592, 5, 1000, "expired"), (2592, 5, 1000, "sold")],
      "second snapshot: sales by id %s" % rows)
snapshot(2, [wool(4)], [{"id": 9, "item": {"id": 2589}, "quantity": 50, "unit_price": 30}])
check(conn.execute("SELECT COUNT(*) FROM bnet_ah_ids WHERE house=110").fetchone()[0] == 2,
      "only the newest snapshot's auctions are remembered")

cfg = {"realm_aliases": {}}
rep = report.daily(conn, cfg, realm="PvP Alliance")
check(rep.get("source") == "bnet" and rep["realm"] == "PvP Alliance" and rep["faction"] == "Alliance",
      "report from Blizzard's snapshots %s" % {k: rep.get(k) for k in ("source", "realm", "faction")})
check(rep["window"]["scans"] == 3 and rep["window"]["first_ts"] == t0, "three snapshots, Blizzard's times %s"
      % rep["window"])
t = rep["totals"]
check(t["units_observed"] == 5 + 40 + 5 + 10 and t["gold_observed"] == 10 * 1000 + 50 * 30,
      "sold: 2 wool auctions, 50 linen %s" % t)
check(rep["window"]["covered_s"] == 2 * 3600, "covered: only the two diffed pairs %s" % rep["window"]["covered_s"])
check(rep["date_sources"] == {d: "bnet" for d in rep["dates"]}, "dates marked as Blizzard's %s" % rep["date_sources"])
check(report.daily(conn, cfg, realm="PvP Horde")["window"] is None, "another house: no report from these")

# own full scans of the same realm: the dates Blizzard covers use the snapshots, the others the scans
with conn:
    for i, ts in enumerate((t0 - 3 * 86400, t0 - 3 * 86400 + 3600)):
        conn.execute("INSERT INTO ah_scans(ts, realm, faction, char, source, total, n, partial, raw_kept, diffed) "
                     "VALUES(?, 'CAMWOW EU5 Realm 4 PvP', 'Alliance', '', 'ahtool', 10, 10, 0, 0, 1)", (ts,))
rep = report.daily(conn, cfg, realm="PvP Alliance")
old = report._date(t0 - 3 * 86400)
check(rep["source"] == "bnet" and rep["date_sources"].get(old) == "scans", "newest date from Blizzard, older from "
      "scans %s" % rep["date_sources"])
# a day with full scans and only snapshots from before sales were tracked: the scans
with conn:
    conn.execute("INSERT INTO bnet_ah_snapshots(ts, realm, faction, house, last_modified, auctions, units, items) "
                 "VALUES(?, 'PvP', 'Alliance', 110, NULL, 5, 5, 1)", (t0 - 3 * 86400 + 1800,))
check(report.daily(conn, cfg, realm="PvP Alliance")["date_sources"].get(old) == "scans",
      "snapshots without sales never hide a day of scans")
rep = report.daily(conn, cfg, date=old, realm="PvP Alliance")
check(rep["source"] == "scans" and rep["window"]["scans"] == 2, "an older date: the own scans")
check(conn.execute("SELECT COUNT(*) FROM ah_sales").fetchone()[0] == 0, "Blizzard's sales never reach ah_sales "
      "(the activity pages)")
# a snapshot stored before sales were tracked: its auctions are fetched again (same Last-Modified), not re-stored
with conn:
    conn.execute("DELETE FROM bnet_ah_ids WHERE house=110")
    conn.execute("DELETE FROM bnet_ah_ids_of WHERE house=110")
n_snap = conn.execute("SELECT COUNT(*) FROM bnet_ah_snapshots").fetchone()[0]
check(bnet.snapshot_houses(conn, fake, s, now=t0 + 3 * 3600) == 0, "same snapshot again: nothing new stored")
check(conn.execute("SELECT COUNT(*) FROM bnet_ah_snapshots").fetchone()[0] == n_snap
      and conn.execute("SELECT COUNT(*) FROM bnet_ah_ids WHERE house=110").fetchone()[0] == 2,
      "but its auctions are remembered for the next one")
n_sales = conn.execute("SELECT COUNT(*) FROM bnet_ah_sales").fetchone()[0]
snapshot(3, [], [{"id": 9, "item": {"id": 2589}, "quantity": 50, "unit_price": 30}])
check(conn.execute("SELECT COUNT(*) FROM bnet_ah_sales").fetchone()[0] == n_sales + 1, "and diffed then")
# joke auctions taken down (10 million gold for a wool cloth) are no sales
with conn:
    sid = conn.execute("SELECT MAX(id) FROM bnet_ah_snapshots").fetchone()[0]
    before = report.daily(conn, cfg, realm="PvP Alliance")["totals"]
    conn.execute("INSERT INTO bnet_ah_sales VALUES(?, ?, ?, 2592, 1, 100000000000, 'sold')", (sid, sid - 1, t0))
    conn.execute("INSERT INTO bnet_ah_sales VALUES(?, ?, ?, 2592, 1, 5000, 'sold')", (sid, sid - 1, t0))
after = report.daily(conn, cfg, realm="PvP Alliance")["totals"]
check(before["outliers"] == 0 and after["outliers"] == 1 and after["gold_observed"] == before["gold_observed"] + 5000
      and after["units_observed"] == before["units_observed"] + 1,
      "above 20 times the typical price: left out; five times: kept %s -> %s" % (before, after))
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
