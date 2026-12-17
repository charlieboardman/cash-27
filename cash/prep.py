"""Preparation workflows (spec 7-8): direct expense, signout, positive
addendum, return addendum. Each allocates IDs transactionally, commits
the active movement, and returns the print context.

Also: opening, donation, correction (spec 7) and exchange/withdrawal
creation (spec 12). Every function runs inside run_command.
"""

from __future__ import annotations

import uuid

from .commands import ValidationFailure
from .model import (BANK, DONATION, FX_COUNTERPARTY, OPENING_EQUITY,
                    RECONCILIATION, SAFE, UNALLOCATED_EXPENSE)
from . import paper, repo


# Public command surface retained for API callers and offline tools.
from .movement import _row, _same_day_seq, next_same_day_seq
from .addenda import _next_addendum, direct_expense_refund_sources, prepare_addendum
from .direct_drafts import DIRECT_DRAFT_FORMAT, load_direct_expense_review
from .direct_payments import (add_direct_expense_receipt, complete_direct_expense,
                              correct_direct_payment, save_direct_expense_review)
from .filing import (_require_inbox_document, attach_direct_expense_voucher,
                     attach_signout_voucher, complete_addendum_document, complete_cash_receipt,
                     direct_voucher_document, file_document, replace_voucher_scan,
                     staged_document_ids, update_signout_purpose, use_direct_voucher_as_receipt,
                     voucher_paper_filed)


def fiscal_year_for(date: str, fy_start_month: int = 9) -> int:
    """Ending-year fiscal label for an ISO date.

    With the configured September start, 2026-09-01 through 2027-08-31
    is FY27.
    """
    y, m = int(date[:4]), int(date[5:7])
    return y + 1 if m >= fy_start_month else y


def _next_voucher_id(conn, date: str, fy_start_month: int) -> str:
    fy = fiscal_year_for(date, fy_start_month)
    cur = conn.execute(
        "SELECT MAX(seq) FROM vouchers WHERE fiscal_year = ?",
        (fy,)).fetchone()
    seq = (cur[0] or 0) + 1
    return f"FY{fy % 100:02d}-{seq:04d}", fy, seq


def _voucher_text(recipient, purpose, notes):
    """Voucher text that prints, checked so the voucher stays one page."""
    return (paper.check(recipient, "recipient", "The name", paper.NAME),
            paper.check(purpose, "purpose", "The purpose", paper.VOUCHER_PURPOSE),
            paper.check(notes, "notes", "Notes", paper.VOUCHER_NOTES, paper.VOUCHER_NOTES_LINES))


def prepare_direct_expense(conn, *, submission_id, date, seq_no, recipient,
                           purpose, notes, usd_cents=0, mxn_centavos=0,
                           fy_start_month=9) -> dict:
    """SAFE -> UNALLOCATED_EXPENSE sparse row, active immediately."""
    recipient, purpose, notes = _voucher_text(recipient, purpose, notes)
    if usd_cents < 0 or mxn_centavos < 0:
        raise ValidationFailure("negative_amount", "Authorized amounts cannot be negative")
    if usd_cents <= 0 and mxn_centavos <= 0:
        raise ValidationFailure("no_amount", "Amount required",
                                {"usd_cents": "positive",
                                 "mxn_centavos": "positive"})
    vid, fy, seq = _next_voucher_id(conn, date, fy_start_month)
    mv = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO vouchers (voucher_id, type, fiscal_year, seq,"
        " recipient, purpose, notes, authorized_usd_cents,"
        " authorized_mxn_centavos) VALUES (?,?,?,?,?,?,?,?,?)",
        (vid, "direct_expense", fy, seq, recipient, purpose, notes,
         usd_cents or None, mxn_centavos or None))
    seq_no = _same_day_seq(conn, date, seq_no, SAFE)
    row = _row(mv, date, seq_no, 0, "expense", SAFE, UNALLOCATED_EXPENSE,
               usd_cents, mxn_centavos, voucher_id=vid)
    ids = repo.insert_rows(conn, submission_id, [row])
    conn.execute(
        "UPDATE transactions SET recipient=?, description=?, notes=?"
        " WHERE txn_id=?", (recipient, purpose, notes, ids[0]))
    return {"voucher_id": vid, "type": "direct_expense",
            "movement_id": mv, "txn_ids": ids,
            "print_url": f"/voucher/{vid}/print"}


def prepare_signout(conn, *, submission_id, date, seq_no, recipient, purpose, notes,
                    usd_cents=0, mxn_centavos=0, fy_start_month=9) -> dict:
    """Create voucher + signout account + SAFE -> FY##-NNNN movement."""
    recipient, purpose, notes = _voucher_text(recipient, purpose, notes)
    if usd_cents < 0 or mxn_centavos < 0:
        raise ValidationFailure("negative_amount",
                                "Signout amounts cannot be negative")
    if usd_cents <= 0 and mxn_centavos <= 0:
        raise ValidationFailure("no_amount", "Amount required")
    vid, fy, seq = _next_voucher_id(conn, date, fy_start_month)
    acct = vid  # signout accounts are named FY##-NNNN (spec 2)
    conn.execute(
        "INSERT INTO vouchers (voucher_id, type, fiscal_year, seq,"
        " recipient, purpose, notes, authorized_usd_cents,"
        " authorized_mxn_centavos) VALUES (?,?,?,?,?,?,?,?,?)",
        (vid, "signout", fy, seq, recipient, purpose, notes,
         usd_cents or None, mxn_centavos or None))
    conn.execute(
        "INSERT INTO accounts (account_id, name, kind,"
        " parent_voucher_id) VALUES (?,?, 'signout', ?)",
        (acct, f"Signout {vid} ({recipient})", vid))
    mv = str(uuid.uuid4())
    seq_no = _same_day_seq(conn, date, seq_no, SAFE, acct)
    row = _row(mv, date, seq_no, 0, "signout", SAFE, acct,
               usd_cents, mxn_centavos, voucher_id=vid)
    ids = repo.insert_rows(conn, submission_id, [row])
    conn.execute("UPDATE transactions SET description=? WHERE txn_id=?",
                 (purpose, ids[0]))
    return {"voucher_id": vid, "type": "signout", "account_id": acct,
            "movement_id": mv, "txn_ids": ids,
            "print_url": f"/voucher/{vid}/print"}


def create_exchange(conn, *, submission_id, date, seq_no, source_account,
                    usd_cents, mxn_centavos, notes="") -> dict:
    """Record active cash movement; receipt review is required for completion.

    All outgoing USD becomes incoming MXN basis (calc_usd = 0).
    """
    if usd_cents <= 0 or mxn_centavos >= 0:
        raise ValidationFailure(
            "bad_exchange",
            "Exchange needs positive USD out and negative MXN (returned)")
    mv = str(uuid.uuid4())
    seq_no = _same_day_seq(conn, date, seq_no, source_account)
    row = _row(mv, date, seq_no, 0, "exchange", source_account,
               FX_COUNTERPARTY, usd_cents, mxn_centavos)
    ids = repo.insert_rows(conn, submission_id, [row])
    conn.execute("UPDATE transactions SET notes=? WHERE txn_id=?",
                 (notes, ids[0]))
    return {"movement_id": mv, "txn_ids": ids}


def create_withdrawal(conn, *, submission_id, date, seq_no, usd_cents,
                      notes="") -> dict:
    """Record BANK -> SAFE cash immediately; its receipt may be filed later."""
    if usd_cents <= 0:
        raise ValidationFailure("bad_withdrawal", "Positive USD required")
    mv = str(uuid.uuid4())
    seq_no = _same_day_seq(conn, date, seq_no, BANK, SAFE)
    row = _row(mv, date, seq_no, 0, "bank_withdrawal", BANK, SAFE,
               usd_cents, 0)
    ids = repo.insert_rows(conn, submission_id, [row])
    conn.execute("UPDATE transactions SET notes=? WHERE txn_id=?",
                 (notes, ids[0]))
    return {"movement_id": mv, "txn_ids": ids}


def create_opening(conn, *, submission_id, date, usd_cents=0, mxn_centavos=0,
                   assigned_rate_milli=None, notes="") -> dict:
    """Genuine initial balance (spec 3: administrator supplies the
    historical MXN-per-USD rate for MXN)."""
    if conn.execute(
            "SELECT 1 FROM transactions WHERE txn_type='opening' AND"
            " posting_state='active' LIMIT 1").fetchone():
        raise ValidationFailure(
            "opening_exists",
            "The ledger already has an active opening balance")
    if usd_cents < 0 or mxn_centavos < 0 or not (
            usd_cents or mxn_centavos):
        raise ValidationFailure("bad_opening",
                                "Enter a positive opening cash amount")
    if mxn_centavos and not assigned_rate_milli:
        raise ValidationFailure(
            "rate_required", "Opening MXN needs the historical rate")
    mv = str(uuid.uuid4())
    seq_no = next_same_day_seq(conn, date, SAFE)
    row = _row(mv, date, seq_no, 0, "opening", OPENING_EQUITY, SAFE,
               usd_cents, mxn_centavos,
               assigned_rate_milli=assigned_rate_milli)
    ids = repo.insert_rows(conn, submission_id, [row])
    return {"movement_id": mv, "txn_ids": ids}


def create_donation(conn, *, submission_id, date, usd_cents=0, mxn_centavos=0,
                    assigned_rate_milli=None, target=SAFE, notes="") -> dict:
    """Donated cash. Into a positive pool: pool proportion (no rate);
    into an empty pool: assigned rate required (spec 3)."""
    if usd_cents < 0 or mxn_centavos < 0 or not (
            usd_cents or mxn_centavos):
        raise ValidationFailure("bad_donation",
                                "Enter a positive donated cash amount")
    if mxn_centavos:
        st = repo.replay_projected(conn).states.get(target)
        if st is not None and st.mxn > 0:
            # The existing pool, not a user-supplied rate, determines the
            # basis of this donation.
            assigned_rate_milli = None
        elif not assigned_rate_milli:
            raise ValidationFailure(
                "rate_required",
                f"Donation into {target}: the pool has no positive MXN "
                f"to inherit basis from; supply the approved rate")
    mv = str(uuid.uuid4())
    seq_no = next_same_day_seq(conn, date, target)
    row = _row(mv, date, seq_no, 0, "donation", DONATION, target,
               usd_cents, mxn_centavos,
               assigned_rate_milli=assigned_rate_milli)
    ids = repo.insert_rows(conn, submission_id, [row])
    return {"movement_id": mv, "txn_ids": ids}


def create_correction(conn, *, submission_id, date, seq_no, direction, usd_cents=0,
                      mxn_centavos=0, assigned_rate_milli=None,
                      related_txn_id=None, reason="", notes="", use_pool_rate=False) -> dict:
    """Adjustment against RECONCILIATION. direction='out' means tracked
    cash was short (cash -> RECONCILIATION); 'in' means over."""
    if direction == "out":
        f, t = SAFE, RECONCILIATION
        usd, mxn = usd_cents, mxn_centavos
    elif direction == "in":
        f, t = RECONCILIATION, SAFE
        usd, mxn = usd_cents, mxn_centavos
        if mxn and not assigned_rate_milli and not use_pool_rate:
            raise ValidationFailure(
                "rate_required", "Positive cash correction needs an "
                "approved rate (spec 3)")
    else:
        raise ValidationFailure("bad_direction", "'in' or 'out'")
    mv = str(uuid.uuid4())
    seq_no = _same_day_seq(conn, date, seq_no, SAFE)
    row = _row(mv, date, seq_no, 0, "adjustment", f, t, usd, mxn,
               assigned_rate_milli=assigned_rate_milli,
               related_row_id=(str(related_txn_id)
                               if related_txn_id else None))
    ids = repo.insert_rows(conn, submission_id, [row])
    conn.execute(
        "UPDATE transactions SET description=?, notes=? WHERE txn_id=?",
        (str(reason).strip(), str(notes).strip(), ids[0]))
    return {"movement_id": mv, "txn_ids": ids}


SAFE_COUNT_NOTE = "Safe count"


def create_safe_count_corrections(
        conn, *, submission_id, date, expected_ledger_revision,
        counted_usd_cents, counted_mxn_centavos, reason="",
        assigned_rate_milli=None, use_pool_rate=False) -> dict:
    """Record a physical SAFE count against one ledger revision.

    Every count is recorded, so each leaves a signed count sheet on file. A
    count that matches posts one 0/0 adjustment; otherwise each nonzero
    currency difference is its own adjustment movement. The count is known by
    its first transaction number (Txn-123, the code on its sheet) and waits
    in Review until its signed sheet is filed.
    """
    if counted_usd_cents < 0 or counted_mxn_centavos < 0:
        raise ValidationFailure(
            "bad_count", "Physical cash counts cannot be negative")
    reason = paper.check(reason, "reason", "The explanation", paper.REASON)
    current_revision = repo.ledger_revision(conn)
    if current_revision != expected_ledger_revision:
        raise repo.ConflictError(
            "The ledger changed after this cash count; compare it again")

    state = repo.replay_projected(conn).states[SAFE]
    delta_usd = counted_usd_cents - state.usd
    delta_mxn = counted_mxn_centavos - state.mxn
    if (delta_usd or delta_mxn) and not reason:
        raise ValidationFailure(
            "reason_required", "Explain why the records need correction")

    if use_pool_rate and delta_mxn > 0:
        if state.mxn <= 0 or state.basis <= 0:
            raise ValidationFailure("rate_required", "Enter a positive MXN per USD rate.")
        assigned_rate_milli = None

    created = []
    for currency, delta in (("USD", delta_usd), ("MXN", delta_mxn)):
        if not delta:
            continue
        result = create_correction(
            conn, submission_id=submission_id, date=date, seq_no=None,
            direction="in" if delta > 0 else "out",
            usd_cents=abs(delta) if currency == "USD" else 0,
            mxn_centavos=abs(delta) if currency == "MXN" else 0,
            assigned_rate_milli=(assigned_rate_milli
                                 if currency == "MXN" and delta > 0
                                 else None),
            reason=reason, notes=f"{SAFE_COUNT_NOTE} · {currency}",
            use_pool_rate=use_pool_rate)
        created.append({"currency": currency, **result})
    if not created:
        result = create_correction(
            conn, submission_id=submission_id, date=date, seq_no=None,
            direction="out", reason=reason or "The count matched the records",
            notes=SAFE_COUNT_NOTE)
        created.append({"currency": None, **result})

    txn_ids = [txn_id for item in created for txn_id in item["txn_ids"]]
    return {
        "book": {"usd": state.usd / 100, "mxn": state.mxn / 100},
        "count": {"usd": counted_usd_cents / 100,
                  "mxn": counted_mxn_centavos / 100},
        "delta": {"usd": delta_usd / 100, "mxn": delta_mxn / 100},
        "txn_ids": txn_ids, "movements": created,
        "count_id": txn_ids[0],
        "print_url": f"/balances/count/{txn_ids[0]}/print",
    }


def safe_count_rows(conn, txn_id) -> list:
    """The adjustments recorded by the safe count that includes txn_id,
    first one first; the first one's number identifies the count."""
    found = conn.execute(
        "SELECT submission_id FROM transactions WHERE txn_id=? AND"
        " txn_type='adjustment' AND notes LIKE ?", (txn_id, SAFE_COUNT_NOTE + "%")).fetchone()
    if not found:
        return []
    return conn.execute(
        "SELECT * FROM transactions WHERE submission_id=? AND txn_type='adjustment'"
        " AND notes LIKE ? ORDER BY txn_id", (found["submission_id"], SAFE_COUNT_NOTE + "%")
    ).fetchall()


def complete_count_sheet(conn, *, count_id, expected_version, document_id) -> dict:
    """File the signed count sheet on every adjustment of that count."""
    rows = safe_count_rows(conn, count_id)
    if not rows or rows[0]["txn_id"] != count_id:
        raise ValidationFailure("not_count", "Safe count not found")
    repo.assert_versions(conn, "transactions", "txn_id", [(count_id, expected_version)])
    if rows[0]["posting_state"] != "active" or conn.execute(
            "SELECT 1 FROM transaction_documents WHERE role='support' AND txn_id IN"
            f" ({','.join('?' for _ in rows)})", [row["txn_id"] for row in rows]).fetchone():
        raise ValidationFailure("not_pending", "This count's sheet is already filed")
    if not document_id:
        raise ValidationFailure("document_required", "Select the signed count sheet")
    _require_inbox_document(conn, document_id)
    file_document(conn, document_id, [row["txn_id"] for row in rows], "physical_count")
    conn.execute("UPDATE transactions SET version=version+1 WHERE txn_id=?", (count_id,))
    return {"count_id": count_id, "document_id": document_id,
            "txn_ids": [row["txn_id"] for row in rows]}
