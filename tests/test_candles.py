"""Open/close per day for the item page's candlesticks (analytics._open_close). Run: python tests/test_candles.py"""
import datetime
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahtool import analytics, db  # noqa: E402

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)
        print("FAIL:", msg)
    else:
        print("PASS", msg)


conn = db.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
OFF = (analytics.EPOCH - datetime.date(1970, 1, 1)).days
D = 2500  # a day number (days since 2020-01-01)
t0 = (D + OFF) * 86400
pts = [(t0 + 3600, 100), (t0 + 7200, 80), (t0 + 20 * 3600, 120),   # day D: 100 -> 80 -> 120
       (t0 + 86400 + 5 * 3600, 90),                                 # day D+1: opens at 120, closes at 90
       (t0 + 3 * 86400 + 3600, 95)]                                 # day D+2 no points; day D+3 95
with conn:
    conn.executemany("INSERT INTO snapshots(realm, item_id, ts, price, available) VALUES('R', 1, ?, ?, 5)", pts)
oc = analytics._open_close(conn, "R", 1, {D - 1, D, D + 1, D + 2, D + 3})
check(D - 1 not in oc, "a day before the first point: no open/close")
check(oc[D] == (100, 120), "first day opens at its first point, closes at its last %s" % (oc[D],))
check(oc[D + 1] == (120, 90), "next day opens where the day before closed %s" % (oc[D + 1],))
check(oc[D + 2] == (90, 90), "a day without points: flat at the price that held %s" % (oc[D + 2],))
check(oc[D + 3] == (90, 95), "and the day after opens there %s" % (oc[D + 3],))
check(analytics._open_close(conn, "R", 2, {D}) == {}, "no points: nothing")
check(set(analytics._open_close(conn, "R", 1, {D + 1})) == {D + 1}, "only the days asked for")

print("\n%d failure(s)" % len(fails))
sys.exit(1 if fails else 0)
