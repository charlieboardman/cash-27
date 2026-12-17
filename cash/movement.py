"""Assign ledger positions and construct movements for preparation commands."""
from __future__ import annotations

from .model import Row


def _row(movement_id, date, seq, line, txn_type, f, t, usd, mxn,
         **kw) -> Row:
    return Row(row_id="pending", movement_id=movement_id, date=date,
               same_day_seq=seq, allocation_line=line, txn_type=txn_type,
               from_account=f, to_account=t, usd=usd, mxn=mxn, **kw)


def next_same_day_seq(conn, date, *cash_accounts):
    """Return the next replay position touching these accounts that day."""
    accounts = tuple(dict.fromkeys(a for a in cash_accounts if a))
    if not accounts:
        row = conn.execute(
            "SELECT COALESCE(MAX(same_day_seq), -1) + 1 FROM transactions"
            " WHERE date=?", (date,)).fetchone()
        return row[0]
    placeholders = ",".join("?" for _ in accounts)
    row = conn.execute(
        f"SELECT COALESCE(MAX(same_day_seq), -1) + 1 FROM transactions"
        f" WHERE date=? AND"
        f" (from_account IN ({placeholders}) OR"
        f" to_account IN ({placeholders}))",
        (date, *accounts, *accounts)).fetchone()
    return row[0]


def _same_day_seq(conn, date, requested, *cash_accounts):
    return (next_same_day_seq(conn, date, *cash_accounts)
            if requested is None else requested)
