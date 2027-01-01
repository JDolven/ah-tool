"""Where recipe items come from on Forever: QuestieDB (https://github.com/Questie/QuestieDB), the database of the
Questie addon. The client tables know that a recipe item exists, not who sells or drops it.

Read at runtime from GitHub, never shipped with AH Tool: QuestieDB's licence is GPLv3 as far as its team can grant it,
with older contributions possibly "all rights reserved". Only what the recipe items need is kept, in
recipe_sources(item_id, data), data = JSON {name, vendors: [{name, zone, side}], drops: {n, names}, quest: bool,
container: bool}; absent keys = none known. Questie does not know trainers' recipe lists, skill levels or prices.

The files are Lua, read line by line with regular expressions - nothing in them is executed.
"""
import hashlib
import json
import re
import sys
import threading
import time
import urllib.request

REPO = "Questie/QuestieDB"
HEAD_URL = "https://api.github.com/repos/%s/commits/master" % REPO
RAW_URL = "https://raw.githubusercontent.com/%s/%%s/%%s" % REPO
# In QuestieDB's own load order (QuestieDB.toc): the base, then what corrects it. Its inherited Classic corrections
# (corrections/Forever/legacy) are left out: they are about quest objectives.
_COR = "src/corrections/Forever/"
ITEM_BASE = "data/Forever/foreverItemDB.lua"
ITEM_FILES = (_COR + "generated/foreverBaseItem.lua", _COR + "traces/foreverItemTraces.lua", _COR + "foreverItemFixes.lua")
NPC_BASE = "data/Forever/foreverNpcDB.lua"
NPC_FILES = (_COR + "generated/foreverBaseNpc.lua", _COR + "traces/foreverNpcTraces.lua", _COR + "foreverNPCFixes.lua")
ZONES = "src/corrections/enum/zones.lua"
FILES = (ITEM_BASE,) + ITEM_FILES + (NPC_BASE,) + NPC_FILES + (ZONES,)

MAX_FILE = 30 * 1024 * 1024
MAX_AGE_S = 7 * 86400
CHECK_S = 3600
MAX_DROP_NAMES = 3   # more creatures than this: only the number is kept

ITEM_FIELDS = {"npcDrops": 2, "objectDrops": 3, "itemDrops": 4, "questRewards": 6, "vendors": 14}

_ROW = re.compile(r"\[(\d+)\] = \{(.*)\},?\s*$")
_ENTRY = re.compile(r"\s+\[(\d+)\] = \{")
_FIELD = re.compile(r"\s+\[(?:itemKeys|npcKeys)\.(\w+)\] = (.*)")
_STRING = re.compile(r"""\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")


def log(*a):
    print("[questie]", *a, file=sys.stderr, flush=True)


def _split(s):
    """The top-level values of a Lua table row, as text."""
    out, depth, start, quote, i = [], 0, 0, None, 0
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == "," and depth == 0:
            out.append(s[start:i])
            start = i + 1
        i += 1
    out.append(s[start:])
    return out


def _ids(s):
    return {int(x) for x in re.findall(r"\d+", s.split("--")[0])}


def _text(s):
    """A Lua string literal as plain text, or None."""
    m = _STRING.match(s)
    if not m:
        return None
    v = re.sub(r"\\(.)", r"\1", m.group(1) if m.group(1) is not None else m.group(2))
    return "".join(c for c in v if c.isprintable()).strip()[:80] or None


def _rows(text, wanted):
    for line in text.splitlines():
        m = _ROW.match(line)
        if m and int(m.group(1)) in wanted:
            yield int(m.group(1)), _split(m.group(2))


def _corrections(text, wanted):
    cur = None
    for line in text.splitlines():
        m = _ENTRY.match(line)
        if m:
            cur = int(m.group(1))
            continue
        if cur in wanted:
            m = _FIELD.match(line)
            if m:
                yield cur, m.group(1), m.group(2)


def parse_items(files, wanted):
    """{item_id: {field: set of ids, "name": str | None}} for the wanted items."""
    out = {}
    for iid, vals in _rows(files[ITEM_BASE], wanted):
        out[iid] = {k: _ids(vals[n - 1]) if len(vals) >= n else set() for k, n in ITEM_FIELDS.items()}
        out[iid]["name"] = _text(vals[0])
    for path in ITEM_FILES:
        for iid, key, val in _corrections(files[path], wanted):
            field, _, op = key.partition("_")
            if field not in ITEM_FIELDS and key != "name" or op not in ("", "add", "remove"):
                continue
            rec = out.setdefault(iid, dict({k: set() for k in ITEM_FIELDS}, name=None))
            if key == "name":
                rec["name"] = _text(val) or rec["name"]
                continue
            ids = _ids(val)
            rec[field] = rec[field] | ids if op == "add" else rec[field] - ids if op == "remove" else ids
    return out


def zone_name(symbol):
    words = symbol.lower().split("_")
    return " ".join(w if i and w in ("of", "the", "and") else w.capitalize() for i, w in enumerate(words))[:60]


def parse_npcs(files, wanted):
    """{npc_id: {name, zone, side}} (None = not known) for the wanted NPCs; side is "A", "H" or "AH"."""
    zones = {}
    for m in re.finditer(r"\[?['\"]?([A-Z][A-Z0-9_]+)['\"]?\]?\s*=\s*(\d+)", files[ZONES]):
        zones.setdefault(int(m.group(2)), m.group(1))

    def zone(v):
        m = re.match(r"\s*zoneIDs\.(\w+)", v)
        if m:
            return zone_name(m.group(1))
        m = re.match(r"\s*(\d+)", v)
        return zone_name(zones[int(m.group(1))]) if m and int(m.group(1)) in zones else None

    def side(v):
        v = _text(v)
        return v if v in ("A", "H", "AH") else None

    out = {}
    for nid, vals in _rows(files[NPC_BASE], wanted):
        vals += [""] * (13 - len(vals))
        out[nid] = {"name": _text(vals[0]), "zone": zone(vals[8]), "side": side(vals[12])}
    for path in NPC_FILES:
        for nid, key, val in _corrections(files[path], wanted):
            fn = {"name": _text, "zoneID": zone, "friendlyToFaction": side}.get(key)
            v = fn(val) if fn else None
            if v:
                out.setdefault(nid, {"name": None, "zone": None, "side": None})[
                    {"zoneID": "zone", "friendlyToFaction": "side"}.get(key, key)] = v
    return out


def parse(files, wanted):
    """{item_id: data} (see the module docstring) for the wanted items that have a known source."""
    items = parse_items(files, wanted)
    few = {i: r["npcDrops"] for i, r in items.items() if 0 < len(r["npcDrops"]) <= MAX_DROP_NAMES}
    npcs = parse_npcs(files, set().union(*(r["vendors"] for r in items.values()), *few.values()) if items else set())
    out = {}
    for iid, r in items.items():
        d = {}
        if r["vendors"]:
            d["vendors"] = [{"name": v.get("name") or "Vendor #%d" % n, "zone": v.get("zone"), "side": v.get("side")}
                            for n in sorted(r["vendors"]) for v in (npcs.get(n) or {},)][:12]
        if r["npcDrops"]:
            d["drops"] = {"n": len(r["npcDrops"]),
                          "names": [npcs[n]["name"] for n in sorted(few.get(iid, ())) if npcs.get(n, {}).get("name")]}
        if r["questRewards"]:
            d["quest"] = True
        if r["objectDrops"] or r["itemDrops"]:
            d["container"] = True
        if d:
            out[iid] = dict(d, name=r["name"]) if r["name"] else d
    return out


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ahtool/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise IOError("%s: larger than %d bytes" % (url, MAX_FILE))
    return data.decode("utf-8", "replace")


def fetch():
    """(commit, {path: text}): every file from the same commit."""
    sha = json.loads(_get(HEAD_URL)).get("sha") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("no commit id from GitHub")
    return sha, {p: _get(RAW_URL % (sha, p)) for p in FILES}


def wanted_items(conn):
    """The recipe items: Forever's (recipe_items) and Classic's (item_tooltip `teaches`)."""
    from . import leveling
    out = {r[0] for r in conn.execute("SELECT item_id FROM recipe_items")}
    for ids in leveling.teaches_map(conn).values():
        out.update(ids)
    return out


def _sig(wanted):
    return hashlib.sha256(",".join(map(str, sorted(wanted))).encode()).hexdigest()[:16]


def refresh(conn, now=None, fetch=fetch):
    """Read QuestieDB again when the last reading is a week old or the recipe items have changed. Returns the number of
    recipe items with a known source, or None when nothing was due. Raises (and keeps the old rows) on a failed
    download or when most of the sources are suddenly gone - the file format has changed then."""
    now = time.time() if now is None else now
    wanted = wanted_items(conn)
    if not wanted:
        return None
    meta = conn.execute("SELECT value FROM meta WHERE key='questie'").fetchone()
    old = json.loads(meta[0]) if meta else {}
    if old.get("sig") == _sig(wanted) and 0 <= now - old.get("ts", 0) < MAX_AGE_S:
        return None
    sha, files = fetch()
    found = parse(files, wanted)
    had = conn.execute("SELECT COUNT(*) FROM recipe_sources WHERE item_id IN (%s)"
                       % ",".join(map(str, sorted(wanted)))).fetchone()[0]
    if not found or len(found) * 2 < had:
        raise ValueError("only %d recipe items with a source (had %d) - format changed? Kept the old ones"
                         % (len(found), had))
    with conn:
        conn.execute("DELETE FROM recipe_sources")
        conn.executemany("INSERT INTO recipe_sources VALUES(?,?)",
                         [(i, json.dumps(d, separators=(",", ":"))) for i, d in sorted(found.items())])
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('questie', ?)",
                     (json.dumps({"ts": int(now), "commit": sha, "sig": _sig(wanted)}),))
    log("recipe sources: %d of %d recipe items (QuestieDB %s)" % (len(found), len(wanted), sha[:10]))
    return len(found)


def load(conn, item_ids=None):
    """{item_id: data} as stored."""
    import sqlite3
    try:
        rows = conn.execute("SELECT item_id, data FROM recipe_sources").fetchall()
    except sqlite3.OperationalError:  # a database from before the table
        return {}
    return {i: json.loads(d) for i, d in rows if item_ids is None or i in item_ids}


def for_realm(sources, realm):
    """The sources without the vendors only the other faction can use, for a realm price key that names a faction
    ("PvP Alliance"). A recipe only they sell keeps its entry (it is still no trainer recipe), marked `other_side`."""
    side = {"alliance": "A", "horde": "H"}.get((realm or "").split(" ")[-1].lower())
    if not side:
        return sources
    out = {}
    for i, d in sources.items():
        own = [v for v in d.get("vendors", ()) if not v["side"] or side in v["side"]]
        if len(own) != len(d.get("vendors", ())):
            d = {k: v for k, v in d.items() if k != "vendors"}
            d.update({"vendors": own} if own else {"other_side": True})
        out[i] = d
    return out


def start(connect, on_change=None):
    """The web version's background thread. A failure is logged and tried again in an hour."""
    def loop():
        while True:
            try:
                conn = connect()
                try:
                    if refresh(conn) is not None and on_change:
                        on_change()
                finally:
                    conn.close()
            except Exception as e:  # noqa - keep the thread alive
                log("not read: %r" % (e,))
            time.sleep(CHECK_S)
    t = threading.Thread(target=loop, name="questie", daemon=True)
    t.start()
    return t
