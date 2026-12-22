"""Blizzard Battle.net Game Data API (optional) - WoW: Forever item data and auction houses.

Nothing here runs unless a client is configured (develop.battle.net -> API Access -> Create Client):
  local app: config.json  "bnet_client_id", "bnet_client_secret"
  web version: environment AHTOOL_BNET_CLIENT_ID, AHTOOL_BNET_CLIENT_SECRET (run_web.py)
Optional: "bnet_region" (eu), "bnet_ruleset" (1 = PvP; 2 Normal, 3 Roleplay, 15 Roleplay PvP), "bnet_houses"
(default: the ruleset's own houses, see RULESET_HOUSES - every ruleset lists all of them, but each house belongs to
one ruleset), "bnet_realm" (realm key the snapshots are compared under; default the ruleset's name, e.g. "PvP").

What it does (a background thread, see start()):
* Item data (static-forever-<region>): the whole item catalogue through the item search (1000 items per request,
  about 18 requests), refreshed daily -> bnet_items: name, quality, vendor sell and buy price. Applied to
  items.vendor_sell / vendor_buy where the game itself (AH Tool Logger, item_sell) has no price - the logger is what
  the client shows right now, the API is the fallback - and names custom Forever items the static data lacks. A few
  custom items are missing from the API and keep what the logger or the hotfix cache says. The web version has no
  logger of its own: there Blizzard's prices win, also over the ones a local app pushes (server.after_static), which
  may come from a client that has not seen a hotfix yet.
  Some items have a sell price in the tables but no vendor buys them (Blinding Powder: 125 copper, refused): the
  item's own page (/data/wow/item/<id>) then has no "Sell Price:" in its tooltip (preview_item.sell_price), while
  the search still lists the table value. check_sellable asks about the items whose vendor price matters (on the
  AH, in a recipe) a batch per round, re-asked monthly -> bnet_item_sellable; such an item's vendor price is 0,
  over Blizzard's table value and over what the game's GetItemInfo reports (apply_unsellable).
* Auction houses (dynamic-forever-<region>): an hourly snapshot of each configured house (items + commodities),
  summarised per item -> bnet_ah_snapshots / bnet_ah_items. No seller names: the API has none. These are kept apart
  from your own scans (ah_scans); compare() puts the newest snapshot next to your newest full scan.
* Sales (bnet_ah_sales): every auction carries a fixed id, so each snapshot is diffed against the previous one of
  its house by id (bnet_ah_ids holds the previous one's auctions): an auction that is gone while it still had time
  left counts as sold (a cancel looks the same), one that could have run out as expired, and a commodity listing with
  fewer units left as that many sold. Only the market report reads them (report.py), never the activity pages, and
  they are not synced: they stay on the machine that fetched them.
* Prices (web version only, feed_prices): every new snapshot also becomes price data of its house, the realm key
  "<realm> <faction>" ("PvP Alliance") as Auctionator keys it: the lowest unit buyout per item as the current price
  and that day's low/high, the units listed as available. It is stored as one more pusher (src_key BNET_SRC) through
  sync.apply, so the normal merge rules hold - the newest observation is the current price, so a scan of your own
  after the snapshot wins until the next one - and the PCs pull it like any other push. "bnet_prices" (environment
  AHTOOL_BNET_PRICES) lists the factions to feed: default all configured houses, "off" for none.
"""
import base64
import email.utils
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_HOSTS = {"eu": "eu.api.blizzard.com", "us": "us.api.blizzard.com", "kr": "kr.api.blizzard.com",
             "tw": "tw.api.blizzard.com"}
TOKEN_URL = "https://oauth.battle.net/token"
# Alliance / Horde / Blackwater (neutral) house of each ruleset. 110/113 matched the PvP auction house in game; the
# neutral ones follow the same pattern in the API's house list (112/115/118 are always empty).
RULESET_HOUSES = {1: {"Alliance": 110, "Horde": 113, "Neutral": 116},
                  2: {"Alliance": 111, "Horde": 114, "Neutral": 117},
                  3: {"Alliance": 119, "Horde": 120, "Neutral": 121},
                  15: {"Alliance": 123, "Horde": 124, "Neutral": 125}}
DEFAULT_HOUSES = RULESET_HOUSES[1]
TIME_LEFT = {"SHORT": 1, "MEDIUM": 2, "LONG": 3, "VERY_LONG": 4}
ITEM_MAX_AGE_S = 86400  # Forever changes vendor prices by hotfix (Bottled Screams 2g 50s -> 50s, Dec 2026)
ITEM_PAGE = 1000              # the item search's largest page
QUALITY = {"POOR": 0, "COMMON": 1, "UNCOMMON": 2, "RARE": 3, "EPIC": 4, "LEGENDARY": 5, "ARTIFACT": 6, "HEIRLOOM": 7}
SELLABLE_BATCH = 300          # items asked about per round (one request each), see check_sellable
SELLABLE_MAX_AGE_S = 30 * 86400
SNAPSHOT_CHECK_S = 600        # look for a new house snapshot every 10 minutes (they change about hourly)
KEEP_SNAPSHOTS = 8 * 24       # per house: a week of market reports (each needs the day before too)
BNET_SRC = -2                 # src_key of Blizzard's prices on the web version (<= 0: counted as the owner's data)
# sync.apply's pusher for them: an owner (its realms are listed), but "system" - it never moves the default realm and
# is not a push from a PC (sync_push_ts, sync_keys)
SOURCE = {"name": "Battle.net API", "owner": True, "key_id": BNET_SRC, "system": True}

SCHEMA = """
CREATE TABLE IF NOT EXISTS bnet_items(id INTEGER PRIMARY KEY, name TEXT, quality INTEGER, sell INTEGER,
    buy INTEGER, buy_qty INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS bnet_item_sellable(id INTEGER PRIMARY KEY, sellable INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS bnet_ah_snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, realm TEXT,
    faction TEXT, house INTEGER, last_modified TEXT, auctions INTEGER, units INTEGER, items INTEGER);
CREATE INDEX IF NOT EXISTS idx_bnet_snap ON bnet_ah_snapshots(realm, faction, ts);
CREATE TABLE IF NOT EXISTS bnet_ah_items(snapshot_id INTEGER, item_id INTEGER, auctions INTEGER, qty INTEGER,
    min_unit INTEGER, median_unit INTEGER, PRIMARY KEY(snapshot_id, item_id));
CREATE TABLE IF NOT EXISTS bnet_ah_ids(house INTEGER, id INTEGER, item_id INTEGER, qty INTEGER, unit INTEGER,
    time_left INTEGER, PRIMARY KEY(house, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bnet_ah_ids_of(house INTEGER PRIMARY KEY, snapshot_id INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS bnet_ah_sales(scan_id INTEGER, prev_scan_id INTEGER, ts INTEGER, item_id INTEGER,
    count INTEGER, unit_price INTEGER, kind TEXT);
CREATE INDEX IF NOT EXISTS idx_bnet_sales_scan ON bnet_ah_sales(scan_id);
"""


class BnetError(Exception):
    pass


def log(*a):
    print("[bnet]", *a, file=sys.stderr, flush=True)


def ensure_schema(conn):
    conn.executescript(SCHEMA)


def settings(cfg):
    """-> dict with the API settings, or None when no client is configured (then nothing of this module runs)."""
    cfg = cfg or {}
    cid, secret = str(cfg.get("bnet_client_id") or "").strip(), str(cfg.get("bnet_client_secret") or "").strip()
    if not cid or not secret:
        return None
    region = str(cfg.get("bnet_region") or "eu").strip().lower()
    if region not in API_HOSTS:
        raise BnetError("bnet_region must be one of %s" % ", ".join(sorted(API_HOSTS)))
    ruleset = int(cfg.get("bnet_ruleset") or 1)
    houses = cfg.get("bnet_houses") or RULESET_HOUSES.get(ruleset)
    if not houses:
        raise BnetError("bnet_ruleset %d has no known houses - set bnet_houses" % ruleset)
    if isinstance(houses, str):  # "Alliance=110,Horde=113,Neutral=116" (environment variable)
        houses = dict(p.split("=", 1) for p in houses.split(",") if "=" in p)
    houses = {str(f).strip(): int(h) for f, h in houses.items() if str(h).strip()}
    for f in houses:
        if f not in ("Alliance", "Horde", "Neutral"):
            raise BnetError("bnet_houses: faction must be Alliance, Horde or Neutral (got %r)" % f)
    prices = cfg.get("bnet_prices")
    if prices is None or (isinstance(prices, str) and prices.strip().lower() in ("", "1", "on", "yes", "true", "all")):
        prices = sorted(houses)
    elif isinstance(prices, str) and prices.strip().lower() in ("0", "off", "no", "false", "none"):
        prices = []
    else:
        if isinstance(prices, str):  # "Alliance,Neutral" (environment variable)
            prices = [p for p in prices.split(",")]
        prices = sorted({str(p).strip() for p in prices if str(p).strip()})
        for f in prices:
            if f not in houses:
                raise BnetError("bnet_prices: %r is not one of the houses (%s)" % (f, ", ".join(sorted(houses))))
    return {"client_id": cid, "client_secret": secret, "region": region, "host": API_HOSTS[region],
            "ruleset": ruleset, "houses": houses,
            "realm": str(cfg.get("bnet_realm") or "").strip(),
            # prices only on the web version: the local app has none of the per-pusher tables (it pulls them)
            "prices": prices if cfg.get("web") else []}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # never carry the token anywhere else
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self, s):
        self.s = s
        self._token, self._exp = None, 0

    def token(self):
        if self._token and time.time() < self._exp - 300:
            return self._token
        basic = base64.b64encode(("%s:%s" % (self.s["client_id"], self.s["client_secret"])).encode()).decode()
        req = urllib.request.Request(TOKEN_URL, data=b"grant_type=client_credentials", method="POST", headers={
            "Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with _opener.open(req, timeout=30) as r:
                d = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise BnetError("token request refused (%d) - check bnet_client_id / bnet_client_secret" % e.code)
        except (OSError, ValueError) as e:
            raise BnetError("token request failed: %s" % e)
        if not d.get("access_token"):
            raise BnetError("token response without access_token")
        self._token, self._exp = d["access_token"], time.time() + int(d.get("expires_in") or 3600)
        return self._token

    def get(self, path, namespace, if_modified_since=None, timeout=120, params=None):
        """-> (status, json | None, last_modified). 404 and 304 are answers, not errors."""
        q = urllib.parse.urlencode(dict({"namespace": "%s-forever-%s" % (namespace, self.s["region"]),
                                         "locale": "en_GB"}, **(params or {})))
        url = "https://%s%s?%s" % (self.s["host"], path, q)
        for attempt in range(4):
            headers = {"Authorization": "Bearer " + self.token(), "Accept-Encoding": "gzip"}
            if if_modified_since:
                headers["If-Modified-Since"] = if_modified_since
            try:
                with _opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        import gzip
                        raw = gzip.decompress(raw)
                    return r.status, json.loads(raw), r.headers.get("Last-Modified")
            except urllib.error.HTTPError as e:
                if e.code in (304, 404):
                    return e.code, None, e.headers.get("Last-Modified")
                if e.code == 401 and attempt == 0:
                    self._token = None  # expired early: get a new one once
                    continue
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise BnetError("%s -> HTTP %d" % (path, e.code))
            except (OSError, ValueError) as e:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise BnetError("%s failed: %s" % (path, e))
        raise BnetError("%s failed" % path)


# ---------------------------------------------------------------- item data

def _en(v):
    """A localised name: the plain string (locale=en_GB) or the en_GB/en_US entry of a {locale: name} dict."""
    if isinstance(v, dict):
        v = v.get("en_GB") or v.get("en_US")
    return v[:255] if isinstance(v, str) and v else None


def refresh_items(conn, cli, max_age_s=ITEM_MAX_AGE_S, now=None, force=False):
    """The whole item catalogue through the item search, ITEM_PAGE items per request in id order, when it is older
    than max_age_s (or force). Returns {"pages", "items"} ({"skipped": True} when fresh)."""
    ensure_schema(conn)
    now = int(now or time.time())
    last_ts = conn.execute("SELECT MIN(ts) FROM bnet_items").fetchone()[0]
    if not force and last_ts and now - last_ts < max_age_s:
        return {"skipped": True}
    last, pages, rows = 0, 0, []
    while pages < 1000:
        st, d, _ = cli.get("/data/wow/search/item", "static", params={
            "orderby": "id", "_pageSize": ITEM_PAGE, "id": "[%d,]" % (last + 1)})
        res = (d or {}).get("results") if st == 200 else None
        if not res:
            break
        pages += 1
        for x in res:
            it = x.get("data") if isinstance(x, dict) else None
            iid = _int((it or {}).get("id"))
            if not iid:
                continue
            last = max(last, iid)
            rows.append((iid, _en(it.get("name")), QUALITY.get((it.get("quality") or {}).get("type")),
                         _int(it.get("sell_price")), _int(it.get("purchase_price")),
                         max(_int(it.get("purchase_quantity")) or 1, 1), now))
        if len(res) < ITEM_PAGE:
            break
    if rows:
        with conn:
            conn.execute("DELETE FROM bnet_items")
            conn.executemany("INSERT OR REPLACE INTO bnet_items VALUES(?,?,?,?,?,?,?)", rows)
    return {"pages": pages, "items": len(rows)}


def check_sellable(conn, cli, batch=SELLABLE_BATCH, max_age_s=SELLABLE_MAX_AGE_S, now=None):
    """Ask Blizzard, item by item, whether a vendor buys it: the item page's tooltip (preview_item) has a sell price
    only then. Only items with a vendor price that matters (an AH price, a recipe reagent or product) and not asked
    in max_age_s; the ones that look like a vendor deal now (AH price below it) first. Returns
    {"asked", "unsellable"}."""
    ensure_schema(conn)
    now = int(now or time.time())
    ids = [r[0] for r in conn.execute(
        "SELECT b.id FROM bnet_items b LEFT JOIN bnet_item_sellable s ON s.id=b.id "
        "WHERE b.sell > 0 AND (s.ts IS NULL OR s.ts < ?) AND (b.id IN (SELECT item_id FROM price_current) "
        "OR b.id IN (SELECT item_id FROM recipe_reagents) OR b.id IN (SELECT created_item_id FROM recipes)) "
        "ORDER BY EXISTS(SELECT 1 FROM price_current p WHERE p.item_id=b.id AND p.price < b.sell) DESC, "
        "s.ts IS NOT NULL, b.id LIMIT ?", (now - max_age_s, int(batch)))]
    rows, bad = [], 0
    for iid in ids:
        st, d, _ = cli.get("/data/wow/item/%d" % iid, "static")
        if st == 200 and isinstance(d, dict):
            pv = d.get("preview_item")
            ok = 1 if isinstance(pv, dict) and isinstance(pv.get("sell_price"), dict) else 0
            bad += 1 - ok
            rows.append((iid, ok, now))
        elif st == 404:
            rows.append((iid, None, now))  # not in the API (any more): asked again next month
    if rows:
        with conn:
            conn.executemany("INSERT OR REPLACE INTO bnet_item_sellable(id, sellable, ts) VALUES(?,?,?)", rows)
    return {"asked": len(rows), "unsellable": bad}


def apply_unsellable(conn):
    """Vendor price 0 (and no "Sell Price:" in the tooltip) for items no vendor buys (bnet_item_sellable), whatever
    the tables or the game's GetItemInfo say. Returns the number of items changed. No table: nothing."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bnet_item_sellable'").fetchone():
        return 0
    before = conn.execute("SELECT total_changes()").fetchone()[0]
    bad = "SELECT id FROM bnet_item_sellable WHERE sellable=0"
    conn.execute("UPDATE items SET vendor_sell=0 WHERE id IN (%s) AND vendor_sell IS NOT 0" % bad)
    changed = conn.execute("SELECT total_changes()").fetchone()[0] - before
    conn.execute("UPDATE item_tooltip SET data=json_remove(data, '$.sell_price') WHERE id IN (%s) AND json_valid(data) "
                 "AND json_extract(data, '$.sell_price') IS NOT NULL" % bad)
    return changed


def _int(v):
    try:
        n = int(v)
        return n if 0 <= n < 2 ** 40 else None
    except (TypeError, ValueError):
        return None


def apply_items(conn):
    """Blizzard's item data into items (and the tooltip): names of unnamed items, vendor sell prices where the game
    itself (item_sell) has none, vendor buy prices - which also re-price the builtin vendor list (thread, vials, ...).
    Returns the number of items changed."""
    try:
        ensure_schema(conn)
        have_sell = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_sell'").fetchone()
        skip = "AND id NOT IN (SELECT id FROM item_sell)" if have_sell else ""
        # not the items no vendor buys: re-pricing them only for apply_unsellable to zero them again counted as a
        # change every round, which dropped the analytics cache every 10 minutes
        buyable = " AND id NOT IN (SELECT id FROM bnet_item_sellable WHERE sellable=0)"
        before = conn.execute("SELECT total_changes()").fetchone()[0]
        # custom Forever items the static data has no name for (in recipes or on the AH): Blizzard's name
        conn.execute("INSERT OR IGNORE INTO items(id, name, quality) SELECT b.id, b.name, b.quality FROM bnet_items b "
                     "WHERE b.name IS NOT NULL AND (b.id IN (SELECT item_id FROM price_current) OR b.id IN "
                     "(SELECT item_id FROM recipe_reagents) OR b.id IN (SELECT created_item_id FROM recipes))")
        conn.execute("UPDATE items SET name=(SELECT b.name FROM bnet_items b WHERE b.id=items.id), "
                     "quality=COALESCE(quality, (SELECT b.quality FROM bnet_items b WHERE b.id=items.id)) "
                     "WHERE (name IS NULL OR name='') AND id IN (SELECT id FROM bnet_items WHERE name IS NOT NULL)")
        conn.execute("UPDATE items SET vendor_sell=(SELECT b.sell FROM bnet_items b WHERE b.id=items.id) "
                     "WHERE id IN (SELECT id FROM bnet_items WHERE sell IS NOT NULL) %s AND vendor_sell "
                     "IS NOT (SELECT b.sell FROM bnet_items b WHERE b.id=items.id)" % (skip + buyable))
        conn.execute("UPDATE items SET vendor_buy=(SELECT b.buy / b.buy_qty FROM bnet_items b WHERE b.id=items.id) "
                     "WHERE id IN (SELECT id FROM bnet_items WHERE buy > 0 AND buy_qty > 0) AND "
                     "vendor_buy IS NOT (SELECT b.buy / b.buy_qty FROM bnet_items b WHERE b.id=items.id)")
        changed = conn.execute("SELECT total_changes()").fetchone()[0] - before
        conn.execute("UPDATE vendor_items SET price=(SELECT i.vendor_buy FROM items i WHERE i.id=vendor_items.item_id) "
                     "WHERE source='builtin' AND item_id IN (SELECT id FROM items WHERE vendor_buy > 0) AND price IS NOT "
                     "(SELECT i.vendor_buy FROM items i WHERE i.id=vendor_items.item_id)")
        conn.execute("UPDATE item_tooltip SET data=(SELECT CASE WHEN b.sell > 0 "
                     "THEN json_set(item_tooltip.data, '$.sell_price', b.sell) "
                     "ELSE json_remove(item_tooltip.data, '$.sell_price') END FROM bnet_items b "
                     "WHERE b.id=item_tooltip.id) "
                     "WHERE id IN (SELECT id FROM bnet_items WHERE sell IS NOT NULL) %s AND "
                     "json_valid(data) AND COALESCE(json_extract(data, '$.sell_price'), 0) IS NOT "
                     "(SELECT b.sell FROM bnet_items b WHERE b.id=item_tooltip.id)" % (skip + buyable))
        changed += apply_unsellable(conn)
        conn.commit()
        return changed
    except Exception as e:  # noqa - never break the caller (static data build, sync) over this
        log("applying item data failed: %r" % (e,))
        return 0


# ---------------------------------------------------------------- auction houses

def summarise(auctions, commodities):
    """API auction lists -> {item_id: (auctions, qty, min_unit, median_unit)} (same rules as a full scan)."""
    per = {}
    for a in auctions or ():
        iid, q = (a.get("item") or {}).get("id"), int(a.get("quantity") or 1)
        b = a.get("buyout")
        if iid and q > 0:
            per.setdefault(iid, []).append((b / q if b else None, q))
    for a in commodities or ():
        iid, q, u = (a.get("item") or {}).get("id"), int(a.get("quantity") or 0), a.get("unit_price")
        if iid and q > 0:
            per.setdefault(iid, []).append((float(u) if u else None, q))
    out = {}
    for iid, rs in per.items():
        priced = sorted((u, q) for u, q in rs if u)
        med = None
        if priced:
            half, acc = sum(q for _, q in priced) / 2.0, 0
            for u, q in priced:
                acc += q
                if acc >= half:
                    med = int(round(u))
                    break
        out[iid] = (len(rs), sum(q for _, q in rs), int(priced[0][0]) if priced else None, med)
    return out


def auction_ids(auctions, commodities):
    """API auction lists -> {auction id: (item_id, qty, unit buyout or 0, time_left 1-4)}."""
    out = {}
    for a in auctions or ():
        aid, iid, q = a.get("id"), (a.get("item") or {}).get("id"), int(a.get("quantity") or 1)
        if isinstance(aid, int) and iid and q > 0:
            b = a.get("buyout")
            out[aid] = (iid, q, int(round(b / q)) if b else 0, TIME_LEFT.get(a.get("time_left"), 4))
    for a in commodities or ():
        aid, iid, q = a.get("id"), (a.get("item") or {}).get("id"), int(a.get("quantity") or 0)
        if isinstance(aid, int) and iid and q > 0:
            out[aid] = (iid, q, int(a.get("unit_price") or 0), TIME_LEFT.get(a.get("time_left"), 4))
    return out


def diff_auctions(prev, cur, gap):
    """prev: [(id, item_id, qty, unit, time_left)] of the previous snapshot, cur: auction_ids() of this one, gap: seconds
    between them -> [(item_id, count, unit_price, kind)], kind sold or expired (market.diff_scans' rules by id: no
    seller names, so no "relisted")."""
    from .market import TIME_LEFT_MIN
    out = []
    for aid, iid, qty, unit, tl in prev:
        c = cur.get(aid)
        if c is None:
            gone = "expired" if unit <= 0 or gap >= TIME_LEFT_MIN.get(tl, 0) else "sold"
            out.append((iid, qty, unit, gone))
        elif c[1] < qty:  # part of a commodity listing was bought
            out.append((iid, qty - c[1], unit, "sold"))
    return out


def _store_sales(conn, house, sid, obs, ids):
    """Diff against the previous snapshot of the house and remember this one's auctions. -> sales stored."""
    from .market import MAX_DIFF_GAP
    prev = conn.execute("SELECT snapshot_id, ts FROM bnet_ah_ids_of WHERE house=?", (house,)).fetchone()
    n = 0
    if prev and 0 < obs - prev[1] <= MAX_DIFF_GAP:
        sales = diff_auctions(conn.execute("SELECT id, item_id, qty, unit, time_left FROM bnet_ah_ids WHERE house=?",
                                           (house,)), ids, obs - prev[1])
        conn.executemany("INSERT INTO bnet_ah_sales VALUES(?,?,?,?,?,?,?)", [(sid, prev[0], obs) + s for s in sales])
        n = len(sales)
    conn.execute("DELETE FROM bnet_ah_ids WHERE house=?", (house,))
    conn.executemany("INSERT INTO bnet_ah_ids VALUES(?,?,?,?,?,?)", [(house, a) + v for a, v in ids.items()])
    conn.execute("INSERT OR REPLACE INTO bnet_ah_ids_of VALUES(?,?,?)", (house, sid, obs))
    return n


def realm_name(cli, s):
    if s["realm"]:
        return s["realm"]
    st, d, _ = cli.get("/data/wow/ruleset/%d" % s["ruleset"], "dynamic")
    name = d.get("name") if st == 200 and isinstance(d, dict) else None
    return name if isinstance(name, str) and name else "Ruleset %d" % s["ruleset"]


def snapshot_houses(conn, cli, s, now=None):
    """Store a new snapshot of every configured house whose data changed. Returns the number stored."""
    ensure_schema(conn)
    realm = realm_name(cli, s)
    stored = 0
    for faction, house in sorted(s["houses"].items()):
        prev = conn.execute("SELECT last_modified, id, ts FROM bnet_ah_snapshots WHERE house=? AND realm=? "
                            "ORDER BY ts DESC LIMIT 1", (house, realm)).fetchone()
        # the auctions of the newest snapshot are not known yet (stored before sales were tracked): fetch it again
        # so the next snapshot can be diffed against it, instead of waiting another hour
        seeded = not prev or conn.execute("SELECT 1 FROM bnet_ah_ids_of WHERE house=?", (house,)).fetchone()
        base = "/data/wow/ruleset/%d/auctions/%d" % (s["ruleset"], house)
        st, items, lm = cli.get(base, "dynamic", if_modified_since=prev[0] if prev and seeded else None)
        if st == 304 or (prev and lm and lm == prev[0]):
            if not seeded and st == 200 and isinstance(items, dict):
                st2, comm, _ = cli.get(base + "/commodities", "dynamic")
                ids = auction_ids(items.get("auctions"), (comm or {}).get("auctions") if st2 == 200 else None)
                if ids:
                    with conn:
                        _store_sales(conn, house, prev[1], observed_ts(lm, prev[2]), ids)
                    log("house %d: %d auctions of the newest snapshot remembered for the next one" % (house, len(ids)))
            continue
        if st != 200 or not isinstance(items, dict):
            log("house %d: HTTP %s" % (house, st))
            continue
        st2, comm, _ = cli.get(base + "/commodities", "dynamic")
        auctions = items.get("auctions") or []
        commodities = (comm or {}).get("auctions") or [] if st2 == 200 else []
        if not auctions and not commodities:
            log("house %d is empty - check bnet_houses" % house)
            continue
        summ = summarise(auctions, commodities)
        ts = int(now or time.time())
        with conn:
            cur = conn.execute("INSERT INTO bnet_ah_snapshots(ts, realm, faction, house, last_modified, auctions, "
                               "units, items) VALUES(?,?,?,?,?,?,?,?)",
                               (ts, realm, faction, house, lm, len(auctions) + len(commodities),
                                sum(v[1] for v in summ.values()), len(summ)))
            sid = cur.lastrowid
            conn.executemany("INSERT INTO bnet_ah_items VALUES(?,?,?,?,?,?)",
                             [(sid, iid) + v for iid, v in summ.items()])
            n_sales = _store_sales(conn, house, sid, observed_ts(lm, ts), auction_ids(auctions, commodities))
            old = [r[0] for r in conn.execute("SELECT id FROM bnet_ah_snapshots WHERE house=? AND realm=? "
                                              "ORDER BY ts DESC LIMIT -1 OFFSET ?", (house, realm, KEEP_SNAPSHOTS))]
            for oid in old:
                conn.execute("DELETE FROM bnet_ah_items WHERE snapshot_id=?", (oid,))
                conn.execute("DELETE FROM bnet_ah_sales WHERE scan_id=?", (oid,))
                conn.execute("DELETE FROM bnet_ah_snapshots WHERE id=?", (oid,))
        stored += 1
        log("house %d (%s %s): %d auctions, %d items, %d gone since the last snapshot"
            % (house, realm, faction, len(auctions) + len(commodities), len(summ), n_sales))
    return stored


# ---------------------------------------------------------------- snapshots as prices (web version)

def price_key(realm, faction):
    """The realm key a house's prices are stored under: Auctionator's "<realm> <faction>"."""
    return ("%s %s" % (realm, faction))[:64]


def observed_ts(last_modified, fallback):
    """When Blizzard took the snapshot (its Last-Modified), never later than when it was fetched."""
    try:
        t = int(email.utils.parsedate_to_datetime(last_modified).timestamp())
    except (TypeError, ValueError, IndexError, OverflowError):
        return int(fallback)
    return min(t, int(fallback)) if t > 0 else int(fallback)


def _fed_key(house):
    return "bnet_fed:%d" % house


def feed_prices(conn, cfg, s):
    """Web version: every snapshot not fed yet -> prices of its house through sync.apply (see the module doc).
    Returns {realm key: snapshots fed}; empty when there was nothing new."""
    if not s.get("prices"):
        return {}
    from . import sync
    ensure_schema(conn)
    sync.ensure_schema(conn)
    aliases = (cfg or {}).get("realm_aliases") or {}
    out = {}
    for faction in s["prices"]:
        house = s["houses"][faction]
        r = conn.execute("SELECT value FROM main.meta WHERE key=?", (_fed_key(house),)).fetchone()
        fed = int(r[0]) if r and str(r[0]).isdigit() else 0
        snaps = conn.execute("SELECT id, ts, realm, last_modified FROM bnet_ah_snapshots WHERE house=? AND id>? "
                             "ORDER BY ts, id", (house, fed)).fetchall()
        for sid, ts, realm, lm in snaps:
            obs = observed_ts(lm, ts)
            day = (obs - sync.DAY_EPOCH_TS) // 86400
            key = price_key(realm, faction)
            canon = aliases.get(key, key)
            # the price chart gets a point only where Blizzard's lowest price moved (the units listed change hourly)
            prev = dict(conn.execute("SELECT item_id, price FROM main.price_current_src WHERE realm=? AND src_key=?",
                                     (canon, BNET_SRC)))
            current, daily, snapshots = [], [], []
            for iid, qty, mn in conn.execute("SELECT item_id, qty, min_unit FROM bnet_ah_items WHERE snapshot_id=?",
                                             (sid,)):
                # what sync.apply accepts (one bad row would refuse the whole batch): a price per unit that fits,
                # never a bid-only item without one
                if not (isinstance(iid, int) and 0 < iid <= sync.INT32 and isinstance(mn, int)
                        and 0 < mn <= sync.PRICE_MAX):
                    continue
                qty = qty if isinstance(qty, int) and 0 <= qty <= sync.QTY_MAX else None
                current.append([key, iid, mn, qty, day, obs])
                daily.append([key, iid, day, mn, mn, qty])
                if prev.get(iid) != mn:
                    snapshots.append([key, iid, obs, mn, qty])
            if current:
                sync.apply(conn, cfg, {"protocol": sync.PROTOCOL, "price_current": current, "price_daily": daily,
                                       "snapshots": snapshots}, SOURCE)
                out[canon] = out.get(canon, 0) + 1
            with conn:
                conn.execute("INSERT OR REPLACE INTO main.meta(key,value) VALUES(?,?)", (_fed_key(house), str(sid)))
    return out


# ---------------------------------------------------------------- compare with your own scans

def compare(conn, faction="Alliance", realm=None, limit=50):
    """Newest Blizzard snapshot of `faction` next to your newest full scan of the same faction."""
    ensure_schema(conn)
    q = "SELECT * FROM bnet_ah_snapshots WHERE faction=?"
    args = [faction]
    if realm:
        q += " AND realm=?"
        args.append(realm)
    snap = conn.execute(q + " ORDER BY ts DESC LIMIT 1", args).fetchone()
    if not snap:
        return {"enabled": True, "snapshot": None, "scan": None, "note": "no Blizzard snapshot for %s yet" % faction}
    snap = dict(zip([c[0] for c in conn.execute("SELECT * FROM bnet_ah_snapshots LIMIT 0").description], snap))
    from . import market
    scan = market.latest_scan(conn, None, faction)
    out = {"enabled": True,
           "snapshot": {k: snap[k] for k in ("id", "ts", "realm", "faction", "house", "last_modified", "auctions",
                                             "units", "items")},
           "scan": None, "summary": None, "items": []}
    if not scan:
        out["note"] = "no full scan of your own for %s to compare with" % faction
        return out
    out["scan"] = {"id": scan["id"], "ts": scan["ts"], "realm": scan["realm"], "auctions": scan["n"],
                   "source": scan.get("source")}
    b = {r[0]: r[1:] for r in conn.execute("SELECT item_id, auctions, qty, min_unit, median_unit FROM bnet_ah_items "
                                           "WHERE snapshot_id=?", (snap["id"],))}
    s = {r[0]: r[1:] for r in conn.execute("SELECT item_id, auctions, qty, min_unit, median_unit FROM ah_scan_items "
                                           "WHERE scan_id=?", (scan["id"],))}
    both = sorted(set(b) & set(s))
    diffs = []
    same_min = 0
    for iid in both:
        bm, sm = b[iid][2], s[iid][2]
        if bm and sm:
            rel = (bm - sm) / float(sm)
            if bm == sm:
                same_min += 1
            diffs.append((abs(rel), iid, rel))
    rels = sorted(abs(d[2]) for d in diffs)
    names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM items")}
    out["summary"] = {
        "items_both": len(both), "items_only_blizzard": len(set(b) - set(s)), "items_only_scan": len(set(s) - set(b)),
        "same_min_price": same_min, "median_abs_diff": round(rels[len(rels) // 2], 4) if rels else None,
        "within_5pct": sum(1 for r in rels if r <= 0.05),
        "units_blizzard": sum(v[1] or 0 for v in b.values()), "units_scan": sum(v[1] or 0 for v in s.values()),
        "age_gap_s": abs(int(snap["ts"]) - int(scan["ts"]))}
    for _a, iid, rel in sorted(diffs, reverse=True)[:limit]:
        out["items"].append({"item_id": iid, "name": names.get(iid),
                             "blizzard": {"auctions": b[iid][0], "qty": b[iid][1], "min_unit": b[iid][2]},
                             "scan": {"auctions": s[iid][0], "qty": s[iid][1], "min_unit": s[iid][2]},
                             "diff": round(rel, 4)})
    return out


# ---------------------------------------------------------------- background worker

def run_once(conn, cli, s, items=True, houses=True, cfg=None):
    res = {}
    if houses and s["houses"]:
        res["snapshots"] = snapshot_houses(conn, cli, s)
    if s.get("prices"):
        # also snapshots stored before prices were fed (the first start after an update): oldest first
        res["prices"] = feed_prices(conn, cfg, s)
    if items:
        res["items"] = refresh_items(conn, cli)
    res["sellable"] = check_sellable(conn, cli)
    # always: a static data rebuild (local) or an owner's static push (web version) replaces the items table
    res["applied"] = apply_items(conn)
    return res


def start(cfg, connect, on_change=None):
    """Start the background thread when a client is configured. Returns the thread or None."""
    try:
        s = settings(cfg)
    except BnetError as e:
        log(e)
        return None
    if not s:
        return None
    cli = Client(s)

    def loop():
        next_items = 0
        while True:
            try:
                conn = connect()
                try:
                    do_items = time.time() >= next_items
                    res = run_once(conn, cli, s, items=do_items, cfg=cfg)
                    if do_items:
                        next_items = time.time() + 6 * 3600
                        if res.get("items", {}).get("items"):
                            log("item data: %s, %d item(s) re-priced" % (res["items"], res.get("applied", 0)))
                    if res.get("sellable", {}).get("unsellable"):
                        log("no vendor buys %d more item(s) (of %d asked)" % (
                            res["sellable"]["unsellable"], res["sellable"]["asked"]))
                    if res.get("prices"):
                        log("prices from the snapshots: %s" % ", ".join(
                            "%s (%d)" % kv for kv in sorted(res["prices"].items())))
                    if on_change and (res.get("snapshots") or res.get("applied") or res.get("prices")):
                        on_change(res)
                finally:
                    conn.close()
            except BnetError as e:
                log(e)
            except Exception as e:  # noqa - keep the thread alive
                log("unexpected error: %r" % (e,))
            time.sleep(SNAPSHOT_CHECK_S)

    t = threading.Thread(target=loop, name="bnet", daemon=True)
    t.start()
    log("Battle.net API enabled (%s, ruleset %d, houses %s%s)" % (
        s["region"], s["ruleset"], s["houses"],
        ", prices for %s" % ", ".join(s["prices"]) if s["prices"] else ""))
    return t


def main(argv=None):
    """python -m ahtool.bnet [items|houses|compare [Alliance]] - run one step by hand (local app config)."""
    import argparse
    from . import config, db
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("cmd", choices=("items", "houses", "compare"))
    ap.add_argument("faction", nargs="?", default="Alliance")
    a = ap.parse_args(argv)
    cfg = config.load()
    conn = db.connect(cfg["db_path"])
    if a.cmd == "compare":
        print(json.dumps(compare(conn, a.faction), indent=1, ensure_ascii=False))
        return 0
    s = settings(cfg)
    if not s:
        print("No Battle.net client configured: set bnet_client_id and bnet_client_secret in config.json.")
        return 1
    cli = Client(s)
    if a.cmd == "items":
        print(refresh_items(conn, cli, force=True), check_sellable(conn, cli), "re-priced:", apply_items(conn))
    else:
        print("snapshots stored:", snapshot_houses(conn, cli, s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
