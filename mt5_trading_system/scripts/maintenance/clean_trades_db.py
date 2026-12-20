"""
One-off cleanup of the trades table after the audit-trail fix.

    python scripts/maintenance/clean_trades_db.py            # dry run: report only
    python scripts/maintenance/clean_trades_db.py --apply    # backup DB, then apply

What it changes (rows are re-labelled, never deleted):
  * VOID   - CLOSED trades with physically impossible P&L for their size. These came from the
             old live->mock fallback, which priced real positions against a fake 1.1000 quote
             (e.g. AUDUSD 0.10 lot = -$4,366 on 2026-11-27).
  * VOID   - OPEN rows without a broker ticket: duplicates written by the old ORDER_EXECUTED
             handler, or rows that can never be matched to a position.
  * STALE  - PENDING rows older than 5 minutes that never received a final status.
Analytics, the panel and the risk counters only use CLOSED rows, so VOID/STALE drop out.
"""
import argparse
import datetime as dt
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from utils.db_logger import DBLogger  # noqa: E402  (ensures new columns exist)

MAX_PLAUSIBLE_PNL_PER_LOT = 20000.0   # $/lot; real worst in this DB is ~ $950/lot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(ROOT, "data", "trading_system.db"))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    DBLogger(args.db)  # migrate schema
    conn = sqlite3.connect(args.db)
    c = conn.cursor()

    phantom = c.execute(
        "SELECT id, symbol, action, volume, pnl, timestamp FROM trades WHERE status='CLOSED' AND volume > 0 "
        "AND ABS(pnl) / volume > ?", (MAX_PLAUSIBLE_PNL_PER_LOT,)).fetchall()
    untracked_open = c.execute("SELECT COUNT(*) FROM trades WHERE status='OPEN' AND ticket IS NULL").fetchone()[0]
    stale_pending = c.execute("SELECT COUNT(*) FROM trades WHERE status='PENDING' AND timestamp < ?",
                              (time.time() - 300,)).fetchone()[0]
    before = c.execute("SELECT COUNT(*), ROUND(SUM(pnl),2) FROM trades WHERE status='CLOSED'").fetchone()

    print(f"Database: {args.db}")
    print(f"CLOSED trades now: {before[0]} totalling ${before[1]}")
    print(f"\nPhantom CLOSED trades (|P&L| > ${MAX_PLAUSIBLE_PNL_PER_LOT:,.0f} per lot) -> VOID: {len(phantom)}")
    for r in phantom:
        when = dt.datetime.fromtimestamp(r[5]).strftime("%Y-%m-%d %H:%M")
        print(f"   #{r[0]:>6} {when} {r[1]:<10} {r[2]:<4} {r[3]:.2f} lots  P&L ${r[4]:,.2f}")
    print(f"OPEN rows without a broker ticket -> VOID: {untracked_open}")
    print(f"PENDING rows that never finished -> STALE: {stale_pending}")

    phantom_sum = sum(r[4] for r in phantom)
    print(f"\nCLOSED after cleanup: {before[0] - len(phantom)} trades totalling ${before[1] - phantom_sum:,.2f}")

    if not args.apply:
        print("\nDry run only. Re-run with --apply to make these changes (a backup is taken first).")
        return

    backup_dir = os.path.join(os.path.dirname(args.db), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    backup = os.path.join(backup_dir, f"trading_system_before_cleanup_{dt.datetime.now():%Y%m%d_%H%M%S}.db")
    dst = sqlite3.connect(backup)
    conn.backup(dst)
    dst.close()
    print(f"\nBackup written: {backup}")

    ids = [r[0] for r in phantom]
    if ids:
        c.executemany("UPDATE trades SET status='VOID', close_reason='PHANTOM_MOCK_PRICE' WHERE id=?",
                      [(i,) for i in ids])
    c.execute("UPDATE trades SET status='VOID', close_reason='LEGACY_UNTRACKED' WHERE status='OPEN' AND ticket IS NULL")
    c.execute("UPDATE trades SET status='STALE' WHERE status='PENDING' AND timestamp < ?", (time.time() - 300,))
    conn.commit()
    print("Applied:", dict(c.execute("SELECT status, COUNT(*) FROM trades GROUP BY status").fetchall()))
    conn.close()


if __name__ == "__main__":
    main()
