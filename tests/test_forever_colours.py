"""Recipe skill colours from the Forever client (staticdata.apply_forever_colours). Run: python tests/test_forever_colours.py"""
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
        print("FAIL:", msg)
    else:
        print("PASS", msg)


fc = staticdata.forever_colours
check(fc(75, 90, 105, 70, 85) == (55, 70, 85), "Bolt of Woolen Cloth: yellow 70, grey 85, learned 15 below yellow")
check(fc(125, 135, 145, 110, 120) == (100, 110, 120), "Bolt of Silk Cloth: no longer grey before it is learned")
check(fc(70, 70, 110, 20, 25) == (20, 20, 25), "learned at yellow: stays so")
check(fc(1, 1, 30, 1, 30) == (1, 1, 30), "unchanged")
check(fc(50, 60, 80, 70, 90) == (50, 70, 90), "Forever higher: never learned later than in Classic")
check(fc(1, 190, 230, 150, 190) == (1, 150, 190), "AtlasLoot's unknown learn level 1 stays 1")
check(fc(75, 90, 105, 0, 85) == (75, 90, 105) and fc(75, 90, 105, 85, 85) == (75, 90, 105),
      "Forever values that make no sense: Classic's")
check(fc(10, 15, 30, 3, 8) == (1, 3, 8), "never below 1")

tmp = tempfile.mkdtemp()
conn = db.connect(os.path.join(tmp, "t.db"))
with conn:
    conn.executemany("INSERT INTO recipes VALUES(?,?,?,?,?,?,?)",
                     [(2964, 3, 2997, 1, 75, 90, 105), (2963, 3, 2996, 1, 1, 25, 50), (99999, 3, None, 1, 1, 10, 20)])
cfg = {"cache_dir": tmp, "wago_build": "1.15.8.63829", "wago_forever_build": "1.60.1.71309"}
with open(os.path.join(tmp, "SkillLineAbility_1.60.1.71309.csv"), "w", encoding="utf-8") as f:
    f.write("AbilityVerb_lang,ID,SkillLine,Spell,MinSkillLineRank,TrivialSkillLineRankHigh,TrivialSkillLineRankLow\n"
            ",2370,197,2964,1,85,70\n,2369,197,2963,1,50,25\n" + ",1,197,1,1,0,0\n" * 10)
check(not staticdata.colours_current(conn, cfg), "not yet current")
check(staticdata.apply_forever_colours(conn, cfg) == 1, "one recipe changed")
rows = {r[0]: tuple(r[1:]) for r in conn.execute("SELECT spell_id, min_skill, low_skill, high_skill FROM recipes")}
check(rows == {2964: (55, 70, 85), 2963: (1, 25, 50), 99999: (1, 10, 20)}, "colours %s" % rows)
check(staticdata.colours_current(conn, cfg), "current after")
check(staticdata.apply_forever_colours(conn, cfg) == 0, "idempotent")
check(not staticdata.colours_current(conn, dict(cfg, wago_forever_build="1.60.2.1")), "another build: not current")
check(staticdata.apply_forever_colours(conn, dict(cfg, wago_forever_build="")) == 0, "switched off: nothing")
check([leveling.chance(s, 55, 70, 85) > 0 for s in (54, 55, 84, 85)] == [False, True, True, False],
      "the planner: usable from 55, grey at 85")
conn.close()

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
