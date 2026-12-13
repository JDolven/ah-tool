"""Disenchant value (ahtool/disenchant.py) and its deals. Run: python tests/test_disenchant.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import make_fixture_db  # noqa: E402
from ahtool import analytics, db, disenchant as DE  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)
    else:
        print("PASS", msg)


# ---------------------------------------------------------------- loot rules
check(DE.loot(4, 2, 10) == [(DE.STRANGE, 1, 2, 80), (DE.LMAGIC, 1, 2, 20)], "uncommon armour 5-15: mostly dust")
check(DE.loot(2, 2, 10) == [(DE.STRANGE, 1, 2, 20), (DE.LMAGIC, 1, 2, 80)], "uncommon weapon: mostly essence")
check(DE.loot(4, 2, 58)[2] == (DE.LBRILLIANT, 1, 1, 5), "uncommon 56-60: a small chance of a Large Brilliant Shard")
check(DE.loot(4, 3, 8) == [(DE.SGLIMMER, 1, 1, 100)], "Forever: rares from item level 5")
check(DE.loot(2, 3, 28) == [(DE.LGLIMMER, 1, 1, 100)], "rare 26-30: Large Glimmering Shard")
check(DE.loot(4, 4, 58) == [(DE.NEXUS, 1, 1, 100)], "epic 56-60: Nexus Crystal")
check(DE.loot(4, 4, 30) is None and DE.loot(4, 1, 30) is None and DE.loot(15, 2, 30) is None
      and DE.loot(4, 2, 3) is None, "no epic below 40, no common, not class 15, not below item level 5")
check((DE.skill(10), DE.skill(23), DE.skill(58), DE.skill(70)) == (1, 25, 200, 225), "required skill by item level")

prices = {DE.STRANGE: 100, DE.LMAGIC: 400}
e = DE.estimate(4, 2, 10, prices.get, 0.05)
# 0.8 * 1.5 * 100 + 0.2 * 1.5 * 400 = 120 + 120
check(e["value"] == 240 and e["net"] == 228 and e["complete"] and e["skill"] == 1, "value and net %s" % e)
e = DE.estimate(4, 2, 10, {DE.STRANGE: 100}.get, 0.05)
check(not e["complete"] and e["value"] == 120, "a material without a price: incomplete %s" % e)
check(DE.estimate(4, 1, 10, prices.get) is None, "not disenchantable: None")

# ---------------------------------------------------------------- the no-disenchant flag
tmp = tempfile.mkdtemp()
files = {}
for build, rows in (("1.15", "1,32768\n2,32768\n3,0\n"), ("1.60", "2,0\n4,32769\n")):
    files[build] = os.path.join(tmp, "ItemSparse_%s.csv" % build)
    with open(files[build], "w", encoding="utf-8") as f:
        f.write("ID,Flags_0\n" + rows)
p = os.path.join(tmp, "t.db")
make_fixture_db.build(p)
conn = db.connect(p)
cfg = {"wago_build": "1.15", "wago_forever_build": "1.60"}
check(not DE.blocked_current(conn, cfg), "not built yet")
check(DE.build_blocked(conn, cfg, lambda t, b: files[b]) == 2, "two flagged")
check(DE.blocked(conn) == {1, 4}, "Forever's flags over Classic's (2 unflagged there) %s" % DE.blocked(conn))
check(DE.blocked_current(conn, cfg) and not DE.blocked_current(conn, dict(cfg, wago_forever_build="1.61")),
      "current for these builds only")

# ---------------------------------------------------------------- deals and the item page
D = make_fixture_db.D
with conn:
    conn.execute("DELETE FROM de_blocked")
    conn.executemany("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?)", [
        (9001, "Test Boots", 2, 10, 4, 1, 1, 5, 0, 1),        # uncommon armour, ilvl 10
        (9002, "Rank Boots", 2, 10, 4, 1, 1, 5, 0, 1),        # the same, flagged no-disenchant
        (DE.STRANGE, "Strange Dust", 1, 1, 7, 12, 1, 1, 0, 20),
        (DE.LMAGIC, "Lesser Magic Essence", 2, 1, 7, 12, 1, 1, 0, 20)])
    conn.execute("INSERT INTO de_blocked VALUES(9002)")
    for iid, price in ((9001, 150), (9002, 150), (DE.STRANGE, 100), (DE.LMAGIC, 400)):
        for k in range(14):
            conn.execute("INSERT INTO price_daily VALUES('PvP',?,?,?,?,?)", (iid, D - k, price, price, 50))
        conn.execute("INSERT INTO price_current VALUES('PvP',?,?,?,?,?)", (iid, price, 50, D, 1790000000))
analytics.invalidate()
dl = {d["item_id"]: d for d in analytics.deals(conn, {})}
b = dl.get(9001)
check(b and "under_disenchant" in b["reasons"] and b["de_value"] == 228 and b["de_profit"] == 78
      and b["de_skill"] == 1 and b["score"] > 0, "a deal below its disenchant value %s" % b)
check(9002 not in dl, "a no-disenchant item is never such a deal")
it = analytics.item_detail(conn, {}, 9001)
de = it["disenchant"]
check(de and de["net"] == 228 and [m["name"] for m in de["mats"]] == ["Strange Dust", "Lesser Magic Essence"]
      and de["confidence"] in ("high", "medium"), "item page: value and the materials %s" % de)
check(analytics.item_detail(conn, {}, 9002)["disenchant"] is None
      and analytics.item_detail(conn, {}, 2589)["disenchant"] is None, "no value where it cannot be disenchanted")
rows = {r["item_id"]: r for r in analytics.item_table(conn, {})["items"]}
check(rows[9001]["de_value"] == 228 and rows[2589]["de_value"] is None, "items table column")
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
