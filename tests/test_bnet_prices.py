"""Battle.net snapshots as prices on the web version (bnet.feed_prices). Run: python tests/test_bnet_prices.py"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import analytics, bnet, db, sync  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)
    else:
        print("PASS", msg)


BASE = {"bnet_client_id": "a", "bnet_client_secret": "b"}

# ---------------------------------------------------------------- settings
check(bnet.settings(BASE)["prices"] == [], "local app: never prices (it pulls them)")
check(bnet.settings(dict(BASE, web=True))["prices"] == ["Alliance", "Horde", "Neutral"], "web: all houses by default")
check(bnet.settings(dict(BASE, web=True, bnet_prices="off"))["prices"] == [], "off")
check(bnet.settings(dict(BASE, web=True, bnet_prices="Neutral, Alliance"))["prices"] == ["Alliance", "Neutral"],
      "a list of factions")
try:
    bnet.settings(dict(BASE, web=True, bnet_prices="Alliance,Goblins"))
    check(False, "unknown faction refused")
except bnet.BnetError:
    check(True, "unknown faction refused")
check(bnet.observed_ts("Fri, 27 Nov 2026 21:22:50 GMT", 1795900000) == 1795814570, "Last-Modified parsed")
check(bnet.observed_ts("Fri, 27 Nov 2026 21:22:50 GMT", 1795800000) == 1795800000, "never later than the fetch")
check(bnet.observed_ts(None, 1795800000) == 1795800000 and bnet.observed_ts("junk", 5) == 5, "no/bad header")

# ---------------------------------------------------------------- feeding
tmp = tempfile.mkdtemp()
conn = db.connect(os.path.join(tmp, "web.db"))
sync.ensure_schema(conn)
bnet.ensure_schema(conn)
now = int(time.time())
lim = sync._limits()
today = lim["today"]
cfg = {"web": True, "realm_aliases": {"PvP": "PvP Alliance"}}
s = bnet.settings(dict(BASE, web=True, bnet_houses="Alliance=110,Horde=113"))
OWN = {"name": "owner", "owner": True, "key_id": None}


def snap(house, faction, ts, items):
    lm = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts))
    with conn:
        sid = conn.execute("INSERT INTO bnet_ah_snapshots(ts, realm, faction, house, last_modified, auctions, units, "
                           "items) VALUES(?,?,?,?,?,?,?,?)", (ts + 30, "PvP", faction, house, lm, 1, 1, 1)).lastrowid
        conn.executemany("INSERT INTO bnet_ah_items VALUES(?,?,?,?,?,?)", [(sid,) + r for r in items])
    return sid


# the owner's own scan an hour ago is the default realm
sync.apply(conn, cfg, {"protocol": sync.PROTOCOL,
                       "price_current": [["PvP Alliance", 2589, 500, 10, today, now - 3600]],
                       "price_daily": [["PvP Alliance", 2589, today, 500, 600, 10]]}, OWN)
push_ts = conn.execute("SELECT value FROM meta WHERE key='sync_push_ts'").fetchone()[0]

# item, auctions, qty, min_unit, median_unit; 99 has no buyout, 98 a price too big for the sync tables
snap(110, "Alliance", now - 1800, [(2589, 3, 40, 450, 480), (2592, 1, 5, 900, 900), (99, 1, 1, None, None),
                                   (98, 1, 1, 10 ** 12, 10 ** 12)])
snap(113, "Horde", now - 1800, [(2589, 2, 7, 700, 700)])
res = bnet.feed_prices(conn, cfg, s)
check(res == {"PvP Alliance": 1, "PvP Horde": 1}, "both houses fed %s" % res)
cur = {(r[0], r[1]): r[2:] for r in conn.execute("SELECT realm, item_id, price, available, src_key FROM price_current")}
check(cur[("PvP Alliance", 2589)] == (450, 40, bnet.BNET_SRC), "newer snapshot beats the older own scan %s"
      % (cur[("PvP Alliance", 2589)],))
check(("PvP Alliance", 2592) in cur and ("PvP Horde", 2589) in cur, "items and houses the scan lacks")
check(not any(k[1] in (98, 99) for k in cur), "no price / too big: skipped, the rest stored")
lo, hi = conn.execute("SELECT low, high FROM price_daily WHERE realm='PvP Alliance' AND item_id=2589 AND day=?",
                      (today,)).fetchone()
check((lo, hi) == (450, 600), "daily merged with the own scan (%s %s)" % (lo, hi))
check(conn.execute("SELECT COUNT(*) FROM snapshots WHERE src_key=?", (bnet.BNET_SRC,)).fetchone()[0] == 3,
      "a chart point per priced item")
st = analytics.status(conn, cfg, "PvP Alliance")
check(st["last_ingest_ts"] and st["last_ingest_ts"] >= now, "Last imported moves %s" % st["last_ingest_ts"])
check(analytics.get_realm(conn) == "PvP Alliance", "the default realm stays the owner's")
check(conn.execute("SELECT value FROM meta WHERE key='sync_push_ts'").fetchone()[0] == push_ts,
      "not counted as a push from a PC")
check(set(analytics.list_realms(conn)) == {"PvP Alliance", "PvP Horde"}, "the Horde house is listed %s"
      % analytics.list_realms(conn))

check(bnet.feed_prices(conn, cfg, s) == {}, "nothing new: nothing fed")

# the next hour: only a moved price gets a chart point; then the owner scans again and wins until the next snapshot
snap(110, "Alliance", now - 600, [(2589, 3, 38, 450, 470), (2592, 1, 5, 850, 850)])
bnet.feed_prices(conn, cfg, s)
check(conn.execute("SELECT COUNT(*) FROM snapshots WHERE src_key=?", (bnet.BNET_SRC,)).fetchone()[0] == 4,
      "unchanged price: no new chart point")
check(conn.execute("SELECT price FROM price_current WHERE realm='PvP Alliance' AND item_id=2592").fetchone()[0] == 850,
      "newest snapshot is the current price")
sync.apply(conn, cfg, {"protocol": sync.PROTOCOL,
                       "price_current": [["PvP Alliance", 2589, 420, 12, today, now - 60]]}, OWN)
check(conn.execute("SELECT price FROM price_current WHERE realm='PvP Alliance' AND item_id=2589").fetchone()[0] == 420,
      "a newer own scan wins over the snapshot")

# where each price comes from: 2589 the own scan just now, 2592 the snapshot
analytics.invalidate()
d = analytics.item_detail(conn, cfg, 2592, "PvP Alliance")["current"]
check(d["source"] == "ah" and d["updated_at"] == now - 600, "item page: AH snapshot and when %s" % d)
check(analytics.item_detail(conn, cfg, 2589, "PvP Alliance")["current"]["source"] == "player", "item page: player")
rows = {r["id"]: r["source"] for r in analytics.search(conn, cfg, "", 50, "PvP Alliance")}
check(rows == {2589: "player", 2592: "ah"}, "list rows carry the source %s" % rows)
st = analytics.status(conn, cfg, "PvP Alliance")
check(st["last_ingest_source"] == "player" and st["price_sources"] == {"ah": 1, "player": 1}
      and st["last_player_ts"] >= now, "status: newest import, counts %s" % st["price_sources"])
st = analytics.status(conn, cfg, "PvP Horde")
check(st["last_ingest_source"] == "ah" and st["last_player_ts"] is None, "status: a house only Blizzard sees")

# off: nothing is fed
check(bnet.feed_prices(conn, cfg, dict(s, prices=[])) == {}, "prices off")
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
