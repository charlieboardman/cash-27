"""Cash advances, returns, additional direct payments and prorated refunds."""
from __future__ import annotations

import uuid

from . import paper, repo
from .commands import ValidationFailure
from .model import SAFE, UNALLOCATED_EXPENSE
from .movement import _row, _same_day_seq


def _next_addendum(conn, voucher_id: str, kind: str) -> tuple[str, int]:
    cur = conn.execute(
        "SELECT MAX(seq) FROM addenda WHERE voucher_id = ?",
        (voucher_id,)).fetchone()
    from . import expense_drafts
    draft, _ = expense_drafts.load(conn, voucher_id)
    seq = max(cur[0] or 0, draft.get("last_settlement_seq", 0)) + 1
    return f"{voucher_id}-A{seq}", seq


def _prorate(total, weights):
    """Split a nonnegative integer total proportionally, with exact cents."""
    if not total:
        return [0] * len(weights)
    denominator = sum(weights)
    if denominator <= 0:
        raise ValidationFailure(
            "coding_unavailable", "The original payment has no usable coding")
    shares = [total * weight // denominator for weight in weights]
    remainder = total - sum(shares)
    order = sorted((index for index, weight in enumerate(weights) if weight),
                   key=lambda index: (total * weights[index] % denominator,
                                      weights[index], -index), reverse=True)
    for index in order[:remainder]:
        shares[index] += 1
    return shares


def _refund_remaining_by_row(conn, source_rows):
    """Remaining refundable USD/MXN on each source allocation line."""
    ids = [row["txn_id"] for row in source_rows]
    placeholders = ",".join("?" for _ in ids)
    refunded = {
        row["related_txn_id"]: (row["usd_cents"], row["mxn_centavos"])
        for row in conn.execute(
            f"SELECT r.related_txn_id, SUM(r.usd_cents) AS usd_cents,"
            f" SUM(r.mxn_centavos) AS mxn_centavos FROM transactions r"
            f" JOIN addenda a ON a.addendum_id=r.addendum_id"
            f" WHERE r.related_txn_id IN ({placeholders})"
            " AND a.kind='return' AND r.posting_state='active'"
            " GROUP BY r.related_txn_id", ids)}
    return {
        row["txn_id"]: (row["usd_cents"] + refunded.get(row["txn_id"], (0, 0))[0],
                        row["mxn_centavos"] + refunded.get(row["txn_id"], (0, 0))[1])
        for row in source_rows
    }


def _refund_remaining(conn, source_rows):
    remaining = _refund_remaining_by_row(conn, source_rows)
    return (sum(amounts[0] for amounts in remaining.values()),
            sum(amounts[1] for amounts in remaining.values()))


def direct_expense_refund_sources(conn, voucher_id):
    """Positive voucher payments with an amount still available to refund."""
    rows = conn.execute(
        "SELECT t.*, a.kind AS source_kind FROM transactions t"
        " LEFT JOIN addenda a ON a.addendum_id=t.addendum_id"
        " WHERE t.voucher_id=? AND t.txn_type='expense'"
        " AND t.posting_state='active'"
        " AND (t.addendum_id IS NULL OR a.kind='positive')"
        " ORDER BY t.date, t.same_day_seq, t.movement_id,"
        " t.allocation_line, t.txn_id", (voucher_id,)).fetchall()
    movements = {}
    for row in rows:
        movements.setdefault(row["movement_id"], []).append(row)
    sources = []
    for payment in movements.values():
        usd, mxn = _refund_remaining(conn, payment)
        if max(0, usd) == 0 and max(0, mxn) == 0:
            continue
        first = payment[0]
        sources.append({
            "txn_id": first["txn_id"], "date": first["date"],
            "reference": first["addendum_id"] or voucher_id,
            "usd_cents": max(0, usd), "mxn_centavos": max(0, mxn)})
    return sources


def _direct_refund_source(conn, voucher_id, source_txn_id, date, seq_no,
                          usd_cents, mxn_centavos):
    if not source_txn_id:
        raise ValidationFailure(
            "refund_source_required", "Choose the payment being refunded")
    first = conn.execute(
        "SELECT t.*, a.kind AS source_kind FROM transactions t"
        " LEFT JOIN addenda a ON a.addendum_id=t.addendum_id"
        " WHERE t.txn_id=? AND t.voucher_id=? AND t.txn_type='expense'"
        " AND t.posting_state='active'", (source_txn_id, voucher_id)).fetchone()
    if not first or first["source_kind"] == "return":
        raise ValidationFailure(
            "bad_refund_source", "Choose an original or additional payment")
    source_rows = conn.execute(
        "SELECT * FROM transactions WHERE movement_id=? AND posting_state='active'"
        " ORDER BY allocation_line, txn_id", (first["movement_id"],)).fetchall()
    if date < first["date"] or (date == first["date"] and seq_no is not None
                                and seq_no <= first["same_day_seq"]):
        raise ValidationFailure(
            "refund_order", "A refund must follow the payment being refunded")
    remaining = _refund_remaining_by_row(conn, source_rows)
    remaining_usd = sum(amounts[0] for amounts in remaining.values())
    remaining_mxn = sum(amounts[1] for amounts in remaining.values())
    if usd_cents > remaining_usd or mxn_centavos > remaining_mxn:
        raise ValidationFailure(
            "refund_exceeds_payment",
            "The refund exceeds the selected payment's remaining amount")
    source_ids = {str(row["txn_id"]) for row in source_rows}
    replayed = repo.replay_projected(conn)
    if any(claim.row_id in source_ids for claim in replayed.open_claims):
        raise ValidationFailure(
            "basis_unresolved",
            "Resolve the selected payment's MXN basis before recording a refund")
    return source_rows, remaining


def _direct_addendum_allocations(source_rows, usd_cents, mxn_centavos, refund,
                                 remaining=None):
    """Copy coding and prorate each currency across the source allocations."""
    source_usd = [max(0, row["usd_cents"]) for row in source_rows]
    source_mxn = [max(0, row["mxn_centavos"]) for row in source_rows]
    if refund:
        usd_weights = [max(0, remaining[row["txn_id"]][0]) for row in source_rows]
        mxn_weights = [max(0, remaining[row["txn_id"]][1]) for row in source_rows]
    else:
        usd_weights, mxn_weights = source_usd, source_mxn
        # A later payment may use a currency the original did not. In that case
        # the original's other currency still supplies the coding proportions.
        if usd_cents and not sum(usd_weights):
            usd_weights = source_mxn
        if mxn_centavos and not sum(mxn_weights):
            mxn_weights = source_usd
    usd_parts = _prorate(usd_cents, usd_weights)
    mxn_parts = _prorate(mxn_centavos, mxn_weights)
    sign = -1 if refund else 1
    return [(source, sign * usd, sign * mxn)
            for source, usd, mxn in zip(source_rows, usd_parts, mxn_parts)]


def _check_direct_addendum_coding(conn, source_rows):
    for row in source_rows:
        account = conn.execute(
            "SELECT kind, active FROM accounts WHERE account_id=?",
            (row["to_account"],)).fetchone()
        class_row = conn.execute(
            "SELECT active FROM classes WHERE class_code=?",
            (row["class_code"],)).fetchone()
        if not account or account["kind"] != "expense" or not account["active"] \
                or row["to_account"] == UNALLOCATED_EXPENSE:
            raise ValidationFailure(
                "coding_unavailable", "The original payment needs an active account code")
        if not class_row or not class_row["active"]:
            raise ValidationFailure(
                "coding_unavailable", "The original payment needs an active class code")


def _carry_direct_receipts(conn, voucher_id, txn_ids):
    documents = conn.execute(
        "SELECT DISTINCT td.document_id FROM transaction_documents td"
        " JOIN transactions t ON t.txn_id=td.txn_id WHERE t.voucher_id=?"
        " AND t.posting_state='active' AND td.role='support'", (voucher_id,)).fetchall()
    for txn_id in txn_ids:
        for document in documents:
            conn.execute(
                "INSERT OR IGNORE INTO transaction_documents"
                " (txn_id, document_id, role) VALUES (?,?,'support')",
                (txn_id, document["document_id"]))


def prepare_addendum(conn, *, submission_id, voucher_id, date, seq_no, kind, reason,
                     usd_cents=0, mxn_centavos=0, addendum_id=None, rounding_zero=False,
                     source_txn_id=None) -> dict:
    """Record a signout cash movement or a coded direct-expense payment/refund."""
    if kind not in ("positive", "return"):
        raise ValidationFailure("bad_kind", "positive or return")
    reason = paper.check(reason, "reason", "The reason", paper.REASON)
    if usd_cents < 0 or mxn_centavos < 0 or not (
            usd_cents or mxn_centavos or (rounding_zero and kind == "return" and addendum_id)):
        raise ValidationFailure(
            "bad_amount", "Enter a positive USD or MXN amount")
    v = conn.execute(
        "SELECT type, status FROM vouchers WHERE voucher_id = ?",
        (voucher_id,)).fetchone()
    if not v or v["type"] not in ("signout", "direct_expense"):
        raise ValidationFailure("not_signout", "Choose an existing signout")
    if v["status"] == "void":
        raise ValidationFailure("voucher_void", "Voucher is void")
    direct = v["type"] == "direct_expense"
    if direct and v["status"] != "complete":
        raise ValidationFailure(
            "not_complete", "Complete the direct expense before adding an addendum")
    if addendum_id is None:
        aid, seq = _next_addendum(conn, voucher_id, kind)
    else:
        import re
        match = re.fullmatch(re.escape(voucher_id) + r"-A([1-9][0-9]*)", addendum_id)
        if not match or conn.execute("SELECT 1 FROM addenda WHERE addendum_id=?", (addendum_id,)).fetchone():
            raise ValidationFailure("addendum_conflict", "This addendum number is unavailable")
        aid, seq = addendum_id, int(match[1])
    mv = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO addenda (addendum_id, voucher_id, seq, kind,"
        " movement_id, reason) VALUES (?,?,?,?,?,?)",
        (aid, voucher_id, seq, kind, mv, reason))
    if not direct:
        acct = voucher_id  # signout accounts are named FY##-NNNN (spec 2)
        if kind == "positive":
            f, t = SAFE, acct
        else:
            f, t = acct, SAFE
            _check_return_limit(conn, voucher_id, usd_cents, mxn_centavos)
        seq_no = _same_day_seq(conn, date, seq_no, SAFE, acct)
        row = _row(mv, date, seq_no, 0, "addendum", f, t, usd_cents,
                   mxn_centavos, voucher_id=voucher_id, addendum_id=aid)
        ids = repo.insert_rows(conn, submission_id, [row])
    else:
        if rounding_zero:
            raise ValidationFailure("bad_amount", "Enter a positive USD or MXN amount")
        remaining = None
        if kind == "return":
            source_rows, remaining = _direct_refund_source(
                conn, voucher_id, source_txn_id, date, seq_no, usd_cents, mxn_centavos)
        else:
            source_rows = conn.execute(
                "SELECT * FROM transactions WHERE voucher_id=?"
                " AND addendum_id IS NULL AND txn_type='expense'"
                " AND posting_state='active' ORDER BY allocation_line, txn_id",
                (voucher_id,)).fetchall()
        if not source_rows:
            raise ValidationFailure(
                "coding_unavailable", "The original payment has no usable coding")
        _check_direct_addendum_coding(conn, source_rows)
        allocations = _direct_addendum_allocations(
            source_rows, usd_cents, mxn_centavos, kind == "return", remaining)
        seq_no = _same_day_seq(conn, date, seq_no, SAFE)
        rows = [_row(mv, date, seq_no, line, "expense", SAFE, source["to_account"],
                     usd, mxn, voucher_id=voucher_id, addendum_id=aid,
                     class_code=source["class_code"],
                     related_row_id=(str(source["txn_id"]) if kind == "return" else None))
                for line, (source, usd, mxn) in enumerate(allocations)]
        ids = repo.insert_rows(conn, submission_id, rows)
        for txn_id, (source, _, _) in zip(ids, allocations):
            conn.execute(
                "UPDATE transactions SET recipient=?, vendor=?, project=?,"
                " description=?, notes=? WHERE txn_id=?",
                (source["recipient"], source["vendor"], source["project"],
                 source["description"], source["notes"], txn_id))
        _carry_direct_receipts(conn, voucher_id, ids)
    return {"addendum_id": aid, "movement_id": mv, "txn_ids": ids,
            "print_url": f"/voucher/{voucher_id}/addendum/{aid}/print"}


def _check_return_limit(conn, voucher_id, usd_cents, mxn_centavos):
    """Return addendum cannot exceed the signout's positive physical
    balance (spec 7)."""
    st = repo.replay_projected(conn).states[voucher_id]
    if usd_cents > st.usd or mxn_centavos > st.mxn:
        raise ValidationFailure(
            "return_exceeds_balance",
            f"Return exceeds signout balance "
            f"({st.usd} cents USD, {st.mxn} centavos MXN held)")
