"""Unfinished coding, explicit payment corrections, completion and late receipts."""
from __future__ import annotations

import json
import uuid

from . import paper, repo
from .commands import ValidationFailure
from .direct_drafts import DIRECT_DRAFT_FORMAT, get_direct_draft
from .filing import (_require_inbox_document, direct_voucher_document,
                     file_document, voucher_paper_filed)
from .model import SAFE, UNALLOCATED_EXPENSE
from .movement import _row


def save_direct_expense_review(conn, *, voucher_id, expected_version, draft,
                               documents_only=False):
    """Persist unfinished coding without posting allocations or filing paper.

    draft is format 2: {"format": 2, "primary_document_id", "use_voucher_as_receipt",
    "receipt_document_ids": [...], "rows": [{"purpose", "project", "usd", "mxn",
    "receipt_total", "class_code", "expense_account", "splits": [...]}]} with
    amounts in minor units. Codes may be missing until the expense is completed.
    Receipts were added to format 2 without a new number so the previous
    release still reads the coding."""
    voucher = conn.execute(
        "SELECT type, status, purpose, notes FROM vouchers WHERE voucher_id=?",
        (voucher_id,)).fetchone()
    if not voucher or voucher["type"] != "direct_expense":
        raise ValidationFailure("not_found", "Direct expense not found")
    repo.assert_versions(conn, "vouchers", "voucher_id",
                         [(voucher_id, expected_version)])
    payment = conn.execute(
        "SELECT * FROM transactions WHERE voucher_id=?"
        " AND posting_state='active' AND to_account='UNALLOCATED_EXPENSE'",
        (voucher_id,)).fetchone()
    if voucher["status"] != "pending" or not payment:
        raise ValidationFailure("not_pending", "Expense is not pending review")
    if documents_only:
        previous = get_direct_draft(conn, voucher_id) or {
            "format": DIRECT_DRAFT_FORMAT, "primary_document_id": None,
            "use_voucher_as_receipt": False, "rows": [{
                "usd": payment["usd_cents"], "mxn": payment["mxn_centavos"],
                "purpose": voucher["purpose"], "project": "", "receipt_total": None,
                "class_code": None, "expense_account": None, "splits": [],
            }]}
        draft = previous | draft
    else:
        _validate_direct_payment(payment, sum(row["usd"] for row in draft["rows"]),
                                 sum(row["mxn"] for row in draft["rows"]), [])
    if not documents_only and "voucher_notes" in draft:
        draft["voucher_notes"] = paper.check(
            draft["voucher_notes"], "notes", "Notes",
            paper.VOUCHER_NOTES, paper.VOUCHER_NOTES_LINES)
    purpose = "" if documents_only else next((row.get("purpose", "") for row in draft["rows"]
                    if row.get("purpose", "").strip()), "")
    if purpose:
        purpose = paper.check(purpose, "purpose", "The purpose",
                              paper.VOUCHER_PURPOSE)
    document_ids = [draft["primary_document_id"]] if draft["primary_document_id"] else []
    document_ids += draft["receipt_document_ids"]
    for row in ([] if documents_only else draft["rows"]):
        for allocation in row["splits"] or [row]:
            account_code = allocation.get("expense_account")
            if account_code:
                account = conn.execute(
                    "SELECT kind, active FROM accounts WHERE account_id=?",
                    (account_code,)).fetchone()
                if not account or account["kind"] != "expense" or \
                        not account["active"] or account_code == UNALLOCATED_EXPENSE:
                    raise ValidationFailure("bad_expense_account",
                                            "Select an active account code")
            class_code = allocation.get("class_code")
            if class_code:
                class_row = conn.execute(
                    "SELECT active FROM classes WHERE class_code=?",
                    (class_code,)).fetchone()
                if not class_row or not class_row["active"]:
                    raise ValidationFailure("bad_class", "Select an active class code")
    if len(document_ids) != len(set(document_ids)):
        raise ValidationFailure("duplicate_document", "Select each document only once")
    filed_voucher = direct_voucher_document(conn, voucher_id)
    if filed_voucher and draft["primary_document_id"] not in (None, filed_voucher):
        raise ValidationFailure("voucher_already_filed", "This voucher is already filed")
    if purpose and purpose != voucher["purpose"] and filed_voucher:
        raise ValidationFailure(
            "voucher_filed",
            "The signed voucher is filed; its purpose is locked.")
    for document_id in document_ids:
        if document_id != draft["primary_document_id"] or document_id != filed_voucher:
            _require_inbox_document(conn, document_id, direct=voucher_id)
    conn.execute(
        "INSERT INTO direct_expense_review_drafts (voucher_id, draft_json)"
        " VALUES (?, ?) ON CONFLICT(voucher_id) DO UPDATE"
        " SET draft_json=excluded.draft_json", (voucher_id, json.dumps(draft)))
    if not documents_only and not filed_voucher:
        from . import history
        changes = {}
        if purpose:
            changes["description"] = purpose
        if "voucher_notes" in draft:
            changes["notes"] = draft["voucher_notes"]
        history.edit_transaction(
            conn, submission_id=str(uuid.uuid4()), txn_id=payment["txn_id"],
            expected_version=payment["version"], changes=changes,
            reason="Voucher updated before filing")
    if not documents_only and "voucher_notes" in draft:
        conn.execute("UPDATE vouchers SET notes=? WHERE voucher_id=?",
                     (draft["voucher_notes"], voucher_id))
        if filed_voucher and draft["voucher_notes"] != voucher["notes"]:
            conn.execute(
                "UPDATE transactions SET notes=?, version=version+1,"
                " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?"
                " AND posting_state='active' AND to_account='UNALLOCATED_EXPENSE'",
                (draft["voucher_notes"], voucher_id))
    if purpose and not filed_voucher:
        conn.execute(
            "UPDATE vouchers SET purpose=?, version=version+1,"
            " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE voucher_id=?", (purpose, voucher_id))
    else:
        conn.execute(
            "UPDATE vouchers SET version=version+1,"
            " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE voucher_id=?", (voucher_id,))
    from .money import to_text
    return {"voucher_id": voucher_id, "version": expected_version + 1,
            "status": "pending", "purpose": purpose or voucher["purpose"],
            "authorized_usd": to_text(payment["usd_cents"]),
            "authorized_mxn": to_text(payment["mxn_centavos"])}


def correct_direct_payment(conn, payment):
    """Ledger correction only. Keep the printed voucher and draft total in sync."""
    vid = payment["voucher_id"]
    if direct_voucher_document(conn, vid):
        raise ValidationFailure("voucher_filed", "The signed voucher is filed; its amount is locked.")
    usd, mxn = payment["usd_cents"], payment["mxn_centavos"]
    if min(usd, mxn) < 0 or not (usd or mxn):
        raise ValidationFailure("bad_amount", "Enter a positive USD or MXN amount")
    conn.execute("UPDATE vouchers SET authorized_usd_cents=?, authorized_mxn_centavos=?,"
                 " version=version+1 WHERE voucher_id=?", (usd, mxn, vid))
    draft = get_direct_draft(conn, vid)
    if draft:
        if len(draft["rows"]) != 1:
            raise ValidationFailure("bad_split", "Review the payment allocations first")
        # Keep allocation work. Completion checks it against the corrected total.
        row = draft["rows"][0]
        row.update(usd=usd or min(row["usd"], 0), mxn=mxn or min(row["mxn"], 0))
        conn.execute("UPDATE direct_expense_review_drafts SET draft_json=? WHERE voucher_id=?",
                     (json.dumps(draft), vid))


def _validate_direct_payment(paid, usd, mxn, allocations):
    """A direct expense's amount is what the voucher paid. Coding cannot change
    it; the only addition is change received in a currency it did not pay."""
    for currency, amount, total in (("USD", paid["usd_cents"], usd),
                                    ("MXN", paid["mxn_centavos"], mxn)):
        if amount and total != amount:
            raise ValidationFailure(
                "amount_changed",
                f"The voucher paid {currency} {amount / 100:,.2f}. The lines must add up to it.")
        if not amount and total > 0:
            raise ValidationFailure(
                "amount_changed",
                f"The voucher paid no {currency}. Enter {currency} only as change received,"
                " with a minus sign.")
    for allocation in allocations:
        face_usd = allocation.get("face_usd_cents") or 0
        face_mxn = allocation.get("face_mxn_centavos") or 0
        if face_usd < 0 or face_mxn < 0:
            raise ValidationFailure("bad_face_value", "Purchase values cannot be negative")
        if allocation["usd_cents"] > 0 and allocation["mxn_centavos"] < 0 \
                and not face_mxn:
            raise ValidationFailure(
                "purchase_value_required",
                "Enter the MXN purchase value to value pesos received as change")


def complete_direct_expense(conn, *, submission_id, voucher_id,
                            expected_version, allocations,
                            voucher_document_id=None,
                            receipt_document_ids=None,
                            use_voucher_as_receipt=False, reviewed_date=None,
                            purpose=None, voucher_notes=None):
    """Code the payment the voucher recorded. Its row is filled in place and
    keeps its transaction number; further split lines join the same movement.

    allocations: list of dicts {expense_account, class_code, usd_cents,
    mxn_centavos, project, description}. They add up to the voucher's payment,
    plus any change received in a currency it did not pay, which needs a
    purchase value.

    The payment stays one movement whatever documents support it. Each
    separate receipt is numbered (FY27-0042-R1, ...) and attached to every
    line; receipt numbers carry no amounts and no line points at them."""
    v = conn.execute(
        "SELECT status, purpose, notes FROM vouchers WHERE voucher_id = ?",
        (voucher_id,)).fetchone()
    if not v:
        raise ValidationFailure("not_found", "Voucher not found")
    if v["status"] != "pending":
        raise ValidationFailure("not_pending", "Voucher not pending")
    repo.assert_versions(conn, "vouchers", "voucher_id",
                         [(voucher_id, expected_version)])
    filed_before = voucher_paper_filed(conn, voucher_id)
    if voucher_notes is not None:
        voucher_notes = paper.check(voucher_notes, "notes", "Notes",
                                   paper.VOUCHER_NOTES, paper.VOUCHER_NOTES_LINES)
    notes = v["notes"] if voucher_notes is None else voucher_notes
    purpose_text = None
    if purpose and not filed_before:
        purpose_text = paper.check(purpose, "purpose", "The purpose",
                                   paper.VOUCHER_PURPOSE)

    payment = conn.execute(
        "SELECT txn_id, movement_id, date, same_day_seq, usd_cents,"
        " mxn_centavos, recipient FROM transactions WHERE voucher_id = ? AND"
        " to_account = 'UNALLOCATED_EXPENSE' AND posting_state='active'",
        (voucher_id,)).fetchone()
    if not payment:
        raise ValidationFailure("no_sparse", "No payment awaiting coding")

    if not allocations:
        raise ValidationFailure("no_allocations",
                                "At least one allocation is required")
    allocations = [dict(allocation) for allocation in allocations]
    alloc_usd = sum(int(a["usd_cents"]) for a in allocations)
    alloc_mxn = sum(int(a["mxn_centavos"]) for a in allocations)
    _validate_direct_payment(payment, alloc_usd, alloc_mxn, allocations)

    for allocation in allocations:
        account = conn.execute(
            "SELECT kind, active FROM accounts WHERE account_id=?",
            (allocation.get("expense_account"),)).fetchone()
        class_code = allocation.get("class_code")
        class_row = conn.execute(
            "SELECT active FROM classes WHERE class_code=?",
            (class_code,)).fetchone()
        if (not account or account["kind"] != "expense" or not account["active"]
                or allocation["expense_account"] == UNALLOCATED_EXPENSE):
            raise ValidationFailure(
                "bad_expense_account", "Select an active expense account")
        if not class_row or not class_row["active"]:
            raise ValidationFailure("bad_class", "Select an active class")

    def faces(allocation):
        return (int(allocation.get("face_usd_cents") or 0) or None,
                int(allocation.get("face_mxn_centavos") or 0) or None)

    first, rest = allocations[0], allocations[1:]
    face_usd, face_mxn = faces(first)
    conn.execute(
        "UPDATE transactions SET to_account=?, class_code=?, usd_cents=?,"
        " mxn_centavos=?, receipt_face_usd_cents=?, receipt_face_mxn_centavos=?,"
        " version=version+1, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
        " WHERE txn_id=?",
        (first["expense_account"], first["class_code"], first["usd_cents"],
         first["mxn_centavos"], face_usd, face_mxn, payment["txn_id"]))
    new_rows = []
    for line, a in enumerate(rest, 1):
        face_usd, face_mxn = faces(a)
        new_rows.append(_row(
            payment["movement_id"], payment["date"], payment["same_day_seq"],
            line, "expense", SAFE, a["expense_account"],
            a["usd_cents"], a["mxn_centavos"], voucher_id=voucher_id,
            receipt_value_mxn=face_mxn, receipt_value_usd=face_usd,
            class_code=a["class_code"]))
    ids = [payment["txn_id"], *repo.insert_rows(conn, submission_id, new_rows)]

    for txn_id, allocation in zip(ids, allocations):
        conn.execute(
            "UPDATE transactions SET recipient=?, project=?, description=?,"
            " notes=? WHERE txn_id=?",
            (payment["recipient"], allocation.get("project", ""),
             allocation.get("description", ""), notes, txn_id))

    receipt_document_ids = list(receipt_document_ids or [])
    if len(set(receipt_document_ids)) != len(receipt_document_ids):
        raise ValidationFailure("duplicate_document", "Attach each receipt only once")
    if voucher_document_id in receipt_document_ids:
        raise ValidationFailure(
            "duplicate_document",
            "The voucher and a receipt must be different documents")
    if voucher_document_id:
        filed_voucher = direct_voucher_document(conn, voucher_id)
        if filed_voucher and filed_voucher != voucher_document_id:
            raise ValidationFailure("voucher_already_filed", "This voucher is already filed")
        if not filed_voucher:
            _require_inbox_document(conn, voucher_document_id, direct=voucher_id)
        # Only the explicit vendor-acknowledgment choice adds the receipt role.
        already_receipt = filed_voucher and conn.execute(
            "SELECT 1 FROM transaction_documents WHERE document_id=? AND role='support'",
            (filed_voucher,)).fetchone()
        roles = ("voucher", "support") if use_voucher_as_receipt or already_receipt else ("voucher",)
        if filed_voucher:
            for txn_id in ids:
                for role in roles:
                    conn.execute("INSERT OR IGNORE INTO transaction_documents"
                                 " (txn_id, document_id, role) VALUES (?, ?, ?)",
                                 (txn_id, voucher_document_id, role))
        else:
            file_document(conn, voucher_document_id, ids, "voucher",
                          roles=roles, voucher_id=voucher_id)
    receipt_ids = _file_direct_receipts(conn, voucher_id, ids, receipt_document_ids,
                                        reviewed_date)

    assignments = ["status='complete'", "version=version+1",
                   "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"]
    params = []
    if purpose_text:
        assignments.insert(1, "purpose=?")
        params.append(purpose_text)
    if voucher_notes is not None:
        assignments.append("notes=?")
        params.append(voucher_notes)
    params.append(voucher_id)
    conn.execute(
        f"UPDATE vouchers SET {', '.join(assignments)} WHERE voucher_id=?",
        params)
    conn.execute("DELETE FROM direct_expense_review_drafts WHERE voucher_id=?",
                 (voucher_id,))
    return {"voucher_id": voucher_id, "txn_ids": ids,
            "receipt_ids": receipt_ids}


def _file_direct_receipts(conn, voucher_id, txn_ids, document_ids,
                          reviewed_date=None) -> list[str]:
    """Number each receipt document and attach it to every line of the payment."""
    next_receipt = conn.execute(
        "SELECT COALESCE(MAX(seq),0)+1 FROM receipts WHERE voucher_id=?",
        (voucher_id,)).fetchone()[0]
    receipt_ids = []
    for offset, document_id in enumerate(document_ids):
        _require_inbox_document(conn, document_id, direct=voucher_id)
        receipt_id = f"{voucher_id}-R{next_receipt + offset}"
        conn.execute(
            "INSERT INTO receipts (receipt_id, voucher_id, seq, document_id,"
            " reviewed_date) VALUES (?,?,?,?, COALESCE(?, strftime('%Y-%m-%d','now')))",
            (receipt_id, voucher_id, next_receipt + offset, document_id, reviewed_date))
        file_document(conn, document_id, txn_ids, "receipt", voucher_id=voucher_id)
        receipt_ids.append(receipt_id)
    return receipt_ids


def add_direct_expense_receipt(conn, *, txn_id, document_id, reviewed_date=None) -> dict:
    """File a late receipt for every active movement in a direct voucher family."""
    row = conn.execute(
        "SELECT t.voucher_id, t.posting_state, v.type, v.status FROM transactions t"
        " JOIN vouchers v USING(voucher_id) WHERE t.txn_id=?", (txn_id,)).fetchone()
    if not row or row["type"] != "direct_expense":
        raise ValidationFailure("not_direct_expense", "Direct expense not found")
    if row["posting_state"] != "active" or row["status"] != "complete":
        raise ValidationFailure(
            "not_complete", "Add receipts to a pending expense in Review")
    voucher_id = row["voucher_id"]
    ids = [line[0] for line in conn.execute(
        "SELECT txn_id FROM transactions WHERE voucher_id=? AND posting_state='active'"
        " ORDER BY allocation_line, txn_id", (voucher_id,))]
    [receipt_id] = _file_direct_receipts(conn, voucher_id, ids, [document_id], reviewed_date)
    conn.execute(
        "UPDATE vouchers SET version=version+1, updated_at="
        " strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?", (voucher_id,))
    return {"voucher_id": voucher_id, "receipt_id": receipt_id, "txn_ids": ids}
