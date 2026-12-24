"""Recipe reagents from the Forever client (staticdata.apply_forever_reagents). Run: python tests/test_forever_reagents.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import db, staticdata  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
    print("PASS" if cond else "FAIL:", msg)


def row(sid, *reagents):
    ids = [i for i, _ in reagents] + [0] * (8 - len(reagents))
    ns = [n for _, n in reagents] + [0] * (8 - len(reagents))
    return ",".join(map(str, [sid, sid] + ids + ns)) + "\n"


tmp = tempfile.mkdtemp()
conn = db.connect(os.path.join(tmp, "t.db"))
with conn:
    conn.executemany("INSERT INTO recipes VALUES(?,4,?,1,1,25,50)", [(7183, 5997), (2330, 118), (5, 6), (7, 8)])
    conn.executemany("INSERT INTO recipe_reagents VALUES(?,?,?)",
                     [(7183, 765, 2), (7183, 3371, 1), (2330, 2447, 1), (5, 10, 3), (7, 11, 1)])
cfg = {"cache_dir": tmp, "wago_forever_build": "1.60"}
with open(os.path.join(tmp, "SpellReagents_1.60.csv"), "w", encoding="utf-8") as f:
    f.write("ID,SpellID," + ",".join(["Reagent_%d" % k for k in range(8)] + ["ReagentCount_%d" % k for k in range(8)])
            + "\n" + row(7183, (765, 1), (2447, 1), (3371, 1)) + row(5, (10, 0)) + row(7, (11, 1), (11, 2))
            + row(999, (1, 1)) + row(1000, (2, 1)) + row(1001, (3, 1)))


def reagents(sid):
    return dict(conn.execute("SELECT item_id, count FROM recipe_reagents WHERE spell_id=?", (sid,)))


check(not staticdata.reagents_current(conn, cfg), "not yet current")
check(staticdata.apply_forever_reagents(conn, cfg) == 2, "two recipes changed")
check(reagents(7183) == {765: 1, 2447: 1, 3371: 1}, "Elixir of Minor Defense: Silverleaf and Peacebloom")
check(reagents(2330) == {2447: 1}, "not in the client table: left alone")
check(reagents(5) == {10: 3}, "a reagent without a count: left alone")
check(reagents(7) == {11: 3}, "the same reagent twice: summed")
check(reagents(999) == {}, "spells that are not recipes add nothing")
check(staticdata.reagents_current(conn, cfg), "current after")
check(staticdata.apply_forever_reagents(conn, cfg) == 0, "idempotent")
check(staticdata.apply_forever_reagents(conn, dict(cfg, wago_forever_build="")) == 0, "switched off: nothing")
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
