"""Disenchant value: what an item is worth as enchanting materials.

Which items: weapons (class 2) and armour (class 4) of quality uncommon (2), rare (3) and epic (4) in an item level
bracket of the client's ItemDisenchantLoot (Forever's has Classic's brackets, plus rare items from item level 5 where
Classic started at 21), minus the items flagged "no disenchant" (ItemSparse Flags_0 & 0x8000: PvP rank gear,
insignias, quest items...) -> table de_blocked, built from the Classic Era ItemSparse with Forever's on top (it holds
only the items Forever changed or added).

What they give is decided by the server and is in no client table: the Classic disenchanting tables (LOOT below,
from the well-known Classic drop rates). Uncommon armour gives mostly dust, uncommon weapons mostly essence, both a
small chance of a shard; rares a shard; epics 2-4 shards or a Nexus Crystal. Forever's own rates may differ.

Value: per material its chance x the average count x its market price (the 14-day market price, else the price
now), summed, then less the AH cut (the materials are sold). Required Enchanting skill: Classic's, by item level.
"""
import csv
import sys

NO_DISENCHANT = 0x8000  # ItemSparse Flags_0: ITEM_FLAG_NO_DISENCHANT

# materials
STRANGE, SOUL, VISION, DREAM, ILLUSION = 10940, 11083, 11137, 11176, 16204
LMAGIC, GMAGIC, LASTRAL, GASTRAL, LMYSTIC, GMYSTIC = 10938, 10939, 10998, 11082, 11134, 11135
LNETHER, GNETHER, LETERNAL, GETERNAL = 11174, 11175, 16202, 16203
SGLIMMER, LGLIMMER, SGLOW, LGLOW, SRADIANT, LRADIANT = 10978, 11084, 11138, 11139, 11177, 11178
SBRILLIANT, LBRILLIANT, NEXUS = 14343, 14344, 20725
MATERIALS = (STRANGE, SOUL, VISION, DREAM, ILLUSION, LMAGIC, GMAGIC, LASTRAL, GASTRAL, LMYSTIC, GMYSTIC, LNETHER,
             GNETHER, LETERNAL, GETERNAL, SGLIMMER, LGLIMMER, SGLOW, LGLOW, SRADIANT, LRADIANT, SBRILLIANT,
             LBRILLIANT, NEXUS)

# uncommon: (min ilvl, max ilvl, (dust, lo, hi), (essence, lo, hi), (shard or None), armour dust %, essence %, shard %)
# weapons swap the dust and essence chances.
UNCOMMON = [
    (5, 15, (STRANGE, 1, 2), (LMAGIC, 1, 2), None, 80, 20, 0),
    (16, 20, (STRANGE, 2, 3), (GMAGIC, 1, 2), SGLIMMER, 75, 20, 5),
    (21, 25, (STRANGE, 4, 6), (LASTRAL, 1, 2), SGLIMMER, 75, 15, 10),
    (26, 30, (SOUL, 1, 2), (GASTRAL, 1, 2), LGLIMMER, 75, 20, 5),
    (31, 35, (SOUL, 2, 5), (LMYSTIC, 1, 2), SGLOW, 75, 20, 5),
    (36, 40, (VISION, 1, 2), (GMYSTIC, 1, 2), LGLOW, 75, 20, 5),
    (41, 45, (VISION, 2, 5), (LNETHER, 1, 2), SRADIANT, 75, 20, 5),
    (46, 50, (DREAM, 1, 2), (GNETHER, 1, 2), LRADIANT, 75, 20, 5),
    (51, 55, (DREAM, 2, 5), (LETERNAL, 1, 2), SBRILLIANT, 75, 20, 5),
    (56, 60, (ILLUSION, 1, 2), (GETERNAL, 1, 2), LBRILLIANT, 75, 20, 5),
    (61, 999, (ILLUSION, 2, 5), (GETERNAL, 2, 3), LBRILLIANT, 75, 20, 5),
]
# rare: one shard; Forever disenchants rares from item level 5 (Classic: 21) - assumed the lowest shard there
RARE = [
    (5, 25, [(SGLIMMER, 1, 1, 100)]),
    (26, 30, [(LGLIMMER, 1, 1, 100)]),
    (31, 35, [(SGLOW, 1, 1, 100)]),
    (36, 40, [(LGLOW, 1, 1, 100)]),
    (41, 45, [(SRADIANT, 1, 1, 100)]),
    (46, 50, [(LRADIANT, 1, 1, 100)]),
    (51, 55, [(SBRILLIANT, 1, 1, 100)]),
    (56, 999, [(LBRILLIANT, 1, 1, 99.5), (NEXUS, 1, 1, 0.5)]),
]
EPIC = [
    (40, 45, [(SRADIANT, 2, 4, 100)]),
    (46, 50, [(LRADIANT, 2, 4, 100)]),
    (51, 55, [(SBRILLIANT, 2, 4, 100)]),
    (56, 60, [(NEXUS, 1, 1, 100)]),
    (61, 999, [(NEXUS, 1, 2, 100)]),
]
# required Enchanting skill (Classic), by item level
SKILL = [(20, 1), (25, 25), (30, 50), (35, 75), (40, 100), (45, 125), (50, 150), (55, 175), (60, 200), (999, 225)]


def log(*a):
    print("[disenchant]", *a, file=sys.stderr)


def loot(class_id, quality, ilvl):
    """[(material item id, min count, max count, chance %)] when the item can be disenchanted by its class, quality
    and item level (not the no-disenchant flag: see blocked()); else None."""
    if class_id not in (2, 4) or not ilvl:
        return None
    if quality == 2:
        for lo, hi, dust, ess, shard, pd, pe, ps in UNCOMMON:
            if lo <= ilvl <= hi:
                if class_id == 2:
                    pd, pe = pe, pd
                out = [(dust[0], dust[1], dust[2], pd), (ess[0], ess[1], ess[2], pe)]
                if shard and ps:
                    out.append((shard, 1, 1, ps))
                return out
        return None
    table = RARE if quality == 3 else EPIC if quality == 4 else None
    for lo, hi, mats in table or ():
        if lo <= ilvl <= hi:
            return list(mats)
    return None


def skill(ilvl):
    for top, s in SKILL:
        if ilvl <= top:
            return s
    return SKILL[-1][1]


def estimate(class_id, quality, ilvl, price_of, ah_cut=0.05):
    """{value, net, skill, complete, mats:[{item_id, min, max, chance, unit}]} or None (not disenchantable by class,
    quality or level). price_of(item_id) -> copper per unit or None. value: the expected material value per
    disenchant; net: after the AH cut; complete: every material had a price (else value counts the priced ones)."""
    lt = loot(class_id, quality, ilvl)
    if not lt:
        return None
    mats, value, complete = [], 0.0, True
    for iid, lo, hi, chance in lt:
        unit = price_of(iid)
        if unit is None:
            complete = False
        else:
            value += chance / 100.0 * (lo + hi) / 2.0 * unit
        mats.append({"item_id": iid, "min": lo, "max": hi, "chance": chance, "unit": unit})
    return {"value": round(value, 1), "net": round(value * (1 - ah_cut), 1), "skill": skill(ilvl),
            "complete": complete, "mats": mats}


# ---------------------------------------------------------------- the no-disenchant flag

SCHEMA = "CREATE TABLE IF NOT EXISTS de_blocked(id INTEGER PRIMARY KEY);"


def _builds(cfg):
    return [b for b in ((cfg or {}).get("wago_build"), (cfg or {}).get("wago_forever_build")) if b]


def blocked_current(conn, cfg):
    r = conn.execute("SELECT value FROM meta WHERE key='de_blocked'").fetchone()
    return (r[0] if r else "") == ",".join(_builds(cfg))


def build_blocked(conn, cfg, download):
    """de_blocked from ItemSparse Flags_0 (Classic Era build, then Forever's over it). download(table, build) ->
    path of the CSV. Returns the number of blocked items."""
    flags = {}
    for build in _builds(cfg):
        with open(download("ItemSparse", build), "r", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    flags[int(r["ID"])] = int(r.get("Flags_0") or 0)
                except (TypeError, ValueError):
                    continue
    if not flags:
        raise ValueError("ItemSparse: no rows")
    ids = [(i,) for i, fl in flags.items() if fl & NO_DISENCHANT]
    conn.executescript(SCHEMA)
    with conn:
        conn.execute("DELETE FROM de_blocked")
        conn.executemany("INSERT INTO de_blocked(id) VALUES(?)", ids)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('de_blocked', ?)", (",".join(_builds(cfg)),))
    log("%d items cannot be disenchanted" % len(ids))
    return len(ids)


def ensure_blocked(conn, cfg):
    """Build de_blocked when missing or from other builds. A failure (no network) is logged: no item is blocked."""
    if blocked_current(conn, cfg):
        return 0
    from . import staticdata
    try:
        return build_blocked(conn, cfg, lambda table, build: staticdata._download(cfg, table, build))
    except Exception as e:  # noqa - never fatal
        log("no-disenchant flags not read: %r" % (e,))
        return 0


def blocked(conn):
    """Set of item ids that cannot be disenchanted (empty when de_blocked was never built)."""
    try:
        return {r[0] for r in conn.execute("SELECT id FROM de_blocked")}
    except Exception:  # noqa - no table
        return set()
