"""QuestieDB recipe sources: parsing, refresh rules and what the planner does with them. Offline.
Run: python tests/test_questie.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import db, questie as q  # noqa: E402

fails = 0


def check(ok, what):
    global fails
    print(("ok   " if ok else "FAIL ") + what)
    fails += not ok


I, N = q.ITEM_FILES, q.NPC_FILES
FILES = {
    q.ITEM_BASE: "QuestieDB.itemData = [[return {\n"
                 "[10] = {'Recipe: It\\'s {odd}, really',{1,2},nil,nil,nil,nil,64,nil,15,0,0,9,1,{5,6}},\n"
                 "[11] = {'Pattern: World Drop',{1,2,3,4}},\n[12] = {'Plans: Nowhere',nil,nil},\n[99] = {'Not wanted',{1}},\n}]]",
    I[0]: "    return {\n        [13] = { -- Recipe: New : https://wowhead.com/forever/item=13/x\n"
          "            [itemKeys.name] = \"Recipe: New\",\n            [itemKeys.vendors] = {7, 8}, -- from 2 pages\n        },\n"
          "        [10] = {\n            [itemKeys.vendors_add] = {7},\n        },\n",
    I[1]: "        [14] = {\n            [itemKeys.npcDrops_add] = {1},\n        },\n",
    I[2]: "        [10] = {\n            [itemKeys.vendors_remove] = {6},\n            [itemKeys.npcDrops] = {},\n"
          "            [itemKeys.questRewards] = {500},\n        },\n",
    q.NPC_BASE: "[1] = {'Wolf',1,1,1,1,0,nil,nil,17,nil,nil,1,nil},\n"
                "[5] = {'Flakk',328,328,15,15,0,{[14]={{52.98,41.97}}},nil,14,nil,nil,29,\"H\",\"Trade Supplies\",6},\n",
    N[0]: "        [7] = { -- Nina\n            [npcKeys.name] = \"Nina <b>\\\"Surefire\\\"\",\n"
          "            [npcKeys.friendlyToFaction] = \"A\",\n            [npcKeys.zoneID] = zoneIDs.REDRIDGE_MOUNTAINS,\n        },\n",
    N[1]: "", N[2]: "",
    q.ZONES: "  DUROTAR = 14,\n  THE_BARRENS = 17, -- x\n",
}
got = q.parse(FILES, {10, 11, 12, 13, 14, 15})
NINA = {"name": 'Nina <b>"Surefire"', "zone": "Redridge Mountains", "side": "A"}
check(got[10] == {"vendors": [{"name": "Flakk", "zone": "Durotar", "side": "H"}, NINA], "quest": True,
                   "name": "Recipe: It's {odd}, really"},
      "base row + add/remove/replace: %s" % got.get(10))
check(got[11] == {"drops": {"n": 4, "names": []}, "name": "Pattern: World Drop"}, "a world drop keeps only the number")
check(got[13]["vendors"] == [NINA, {"name": "Vendor #8", "zone": None, "side": None}], "an unknown NPC gets its id")
check(got[14] == {"drops": {"n": 1, "names": ["Wolf"]}}, "a few creatures are named")
check(set(got) == {10, 11, 13, 14}, "no source, no row; unwanted items left out")

HORDE = {"name": "Flakk", "zone": "Durotar", "side": "H"}
check(got[13]["name"] == "Recipe: New", "a Forever item's name comes from the corrections")
check(q.for_realm(got, "PvP Alliance")[10]["vendors"] == [NINA] and q.for_realm(got, "PvP Horde")[10]["vendors"] == [HORDE]
      and len(got[10]["vendors"]) == 2, "only the realm's own faction's vendors, the stored data untouched")
only = q.for_realm({1: {"vendors": [HORDE], "quest": True}}, "PvP Alliance")
check(only == {1: {"quest": True, "other_side": True}}, "sold to the other faction only: %s" % only)
check(q.for_realm(got, "PvP Neutral") is got and q.for_realm(got, None) is got, "no faction, no filter")

conn = db.connect(os.path.join(tempfile.mkdtemp(), "q.db"))
calls = []


def fetch(files=FILES):
    calls.append(1)
    return "a" * 40, files


check(q.refresh(conn, now=1000, fetch=fetch) is None and not calls, "no recipe items: nothing is downloaded")
with conn:
    conn.executemany("INSERT INTO recipe_items VALUES(?,?)", [(100 + i, i) for i in (10, 11, 12, 13, 14)])
check(q.refresh(conn, now=1000, fetch=fetch) == 4 and set(q.load(conn)) == {10, 11, 13, 14}, "first reading stored")
check(q.refresh(conn, now=1000 + q.MAX_AGE_S - 1, fetch=fetch) is None and len(calls) == 1, "not again within a week")
with conn:
    conn.execute("INSERT INTO recipe_items VALUES(115,15)")
check(q.refresh(conn, now=2000, fetch=fetch) == 4, "again when the recipe items change")
LATER = 2000 + q.MAX_AGE_S
try:
    q.refresh(conn, now=LATER, fetch=lambda: fetch(dict.fromkeys(FILES, "")))
    check(False, "a changed format must raise")
except ValueError:
    check(len(q.load(conn)) == 4, "a changed format keeps the old sources")
check(q.refresh(conn, now=LATER, fetch=fetch) == 4, "... and is tried again")
with conn:
    conn.execute("DROP TABLE recipe_sources")
check(q.load(conn) == {}, "a database from before the table")

print("\n%d failure(s)" % fails)
sys.exit(1 if fails else 0)
