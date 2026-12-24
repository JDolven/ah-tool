"""Items made per craft from the Forever client (staticdata.apply_forever_yields). Run: python tests/test_forever_yields.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import db, leveling, staticdata  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
    print("PASS" if cond else "FAIL:", msg)


tmp = tempfile.mkdtemp()
conn = db.connect(os.path.join(tmp, "t.db"))
with conn:
    conn.executemany("INSERT INTO recipes VALUES(?,?,?,?,1,25,50)", [
        (17551, 4, 13423, 1), (3931, 9, 4365, 1), (19566, 3, 15409, 1), (14810, 10, 11290, 1), (2330, 4, 118, 1),
        (24266, 4, 19931, 3)])
cfg = {"cache_dir": tmp, "wago_forever_build": "1.60"}
with open(os.path.join(tmp, "SpellEffectCreateItem_1.60.csv"), "w", encoding="utf-8") as f:
    f.write("ID,Effect,EffectItemType,Variance,EffectBasePointsF,SpellID\n"
            "1,24,13423,0,2,17551\n2,24,4365,1,2,3931\n3,24,15409,0,0,19566\n4,24,217287,0,5,14810\n"
            "5,6,118,0,9,2330\n6,24,19931,0,3,24266\n")
check(not staticdata.yields_current(conn, cfg), "not yet current")
check(staticdata.apply_forever_yields(conn, cfg) == 2, "two recipes changed")
rows = dict(conn.execute("SELECT spell_id, num_created FROM recipes"))
check(rows[17551] == 2, "Stonescale Oil makes 2")
check(rows[3931] == 2, "random yield: the average")
check(rows[19566] == 1, "0 in the client is not a yield")
check(rows[14810] == 1, "another item: left alone")
check(rows[2330] == 1, "not a create-item effect: left alone")
check(rows[24266] == 3, "unchanged")
check(staticdata.yields_current(conn, cfg), "current after")
check(staticdata.apply_forever_yields(conn, cfg) == 0, "idempotent")
check(staticdata.apply_forever_yields(conn, dict(cfg, wago_forever_build="")) == 0, "switched off: nothing")
check(leveling.cooldown_hours(1317279, None) == 48, "Transmute: Legionite is on a cooldown although it has no name")
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
