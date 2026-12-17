"""Document availability and filing for cash movements and vouchers."""
from __future__ import annotations

import json

from . import paper, repo
from .commands import ValidationFailure
from .direct_drafts import get_direct_draft, load_direct_expense_review


def _require_inbox_document(conn, document_id, *, direct=None, paper=None):
    """Recheck reservations inside the write command, including for stale tabs."""
    from .document_jobs import require_ready
    require_ready(conn, document_id)
    row = conn.execute(
        "SELECT state FROM documents WHERE document_id=?",
        (document_id,)).fetchone()
    if not row or row["state"] != "inbox" or document_id in staged_document_ids(
            conn, except_direct=direct, except_paper=paper):
        raise ValidationFailure(
            "document_unavailable",
            "The selected document is no longer available in the inbox",
            {"document_id": "not available"})


def file_document(conn, document_id, txn_ids, doc_type, *, roles=("support",),
                  voucher_id=None):
    """Attach a document to transactions in each role and mark it filed."""
    for txn_id in txn_ids:
        for role in roles:
            conn.execute("INSERT INTO transaction_documents (txn_id, document_id, role)"
                         " VALUES (?, ?, ?)", (txn_id, document_id, role))
    conn.execute(
        "UPDATE documents SET state='filed', doc_type=?, voucher_id=COALESCE(?, voucher_id),"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE document_id=?",
        (doc_type, voucher_id, document_id))


def voucher_paper_filed(conn, voucher_id) -> bool:
    """True once any signed voucher document is filed for the voucher."""
    return conn.execute(
        "SELECT 1 FROM transaction_documents td JOIN transactions t"
        " ON t.txn_id=td.txn_id WHERE t.voucher_id=?"
        " AND t.addendum_id IS NULL AND t.posting_state='active'"
        " AND td.role='voucher' LIMIT 1",
        (voucher_id,)).fetchone() is not None


def update_signout_purpose(conn, *, voucher_id, expected_version, purpose,
                           sync_transaction=True) -> dict:
    """Change the one voucher text while its signed paper is still unfiled."""
    voucher = conn.execute(
        "SELECT type, status FROM vouchers WHERE voucher_id=?",
        (voucher_id,)).fetchone()
    if not voucher or voucher["type"] != "signout":
        raise ValidationFailure("not_signout", "Signout voucher not found")
    if voucher["status"] == "void":
        raise ValidationFailure("voucher_void", "Voucher is void")
    repo.assert_versions(conn, "vouchers", "voucher_id",
                         [(voucher_id, expected_version)])
    if voucher_paper_filed(conn, voucher_id):
        raise ValidationFailure(
            "voucher_filed",
            "The signed voucher is filed; its purpose is locked.")
    text = paper.check(purpose, "purpose", "The purpose", paper.VOUCHER_PURPOSE)
    if not text:
        raise ValidationFailure("purpose_required", "Enter the purpose.",
                                {"purpose": "required"})
    conn.execute(
        "UPDATE vouchers SET purpose=?, version=version+1, updated_at="
        " strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?",
        (text, voucher_id))
    if sync_transaction:
        conn.execute(
            "UPDATE transactions SET description=?, version=version+1,"
            " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
            " WHERE voucher_id=? AND txn_type='signout' AND posting_state='active'",
            (text, voucher_id))
    return {"voucher_id": voucher_id, "purpose": text,
            "version": expected_version + 1}


def attach_signout_voucher(conn, *, voucher_id, expected_version,
                           document_id) -> dict:
    """File the signed custody voucher without closing the signout.

    A signout becomes complete only after its overall reconciliation; attaching
    its custody paper resolves the review blocker but does not change cash or
    prematurely close the voucher.
    """
    voucher = conn.execute(
        "SELECT type, status FROM vouchers WHERE voucher_id=?",
        (voucher_id,)).fetchone()
    if not voucher or voucher["type"] != "signout":
        raise ValidationFailure("not_signout", "Signout voucher not found")
    if voucher["status"] == "void":
        raise ValidationFailure("voucher_void", "Voucher is void")
    repo.assert_versions(conn, "vouchers", "voucher_id",
                         [(voucher_id, expected_version)])
    _require_inbox_document(conn, document_id)
    txns = conn.execute(
        "SELECT txn_id FROM transactions WHERE voucher_id=? AND"
        " txn_type='signout' AND posting_state='active' ORDER BY txn_id",
        (voucher_id,)).fetchall()
    if not txns:
        raise ValidationFailure("missing_movement",
                                "Signout movement not found")
    if conn.execute(
            "SELECT 1 FROM transaction_documents td JOIN transactions t"
            " ON t.txn_id=td.txn_id WHERE t.voucher_id=? AND"
            " t.txn_type='signout' AND t.posting_state='active' AND"
            " td.role='voucher' LIMIT 1", (voucher_id,)).fetchone():
        raise ValidationFailure(
            "voucher_already_filed", "This signout voucher is already filed")
    file_document(conn, document_id, [txn["txn_id"] for txn in txns], "voucher",
                  roles=("voucher",), voucher_id=voucher_id)
    conn.execute(
        "UPDATE vouchers SET version=version+1, updated_at="
        " strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?",
        (voucher_id,))
    return {"voucher_id": voucher_id, "document_id": document_id,
            "paperwork": "complete"}


def replace_voucher_scan(conn, *, voucher_id, old_document_id, document_id):
    """Swap the current voucher paper without changing the cash movement."""
    voucher = conn.execute("SELECT type, status FROM vouchers WHERE voucher_id=?",
                           (voucher_id,)).fetchone()
    if not voucher or voucher["status"] == "void":
        raise ValidationFailure("not_found", "Active voucher not found")
    old = conn.execute(
        "SELECT * FROM documents WHERE document_id=? AND state='filed'"
        " AND doc_type='voucher' AND voucher_id=?",
        (old_document_id, voucher_id)).fetchone()
    links = conn.execute(
        "SELECT td.* FROM transaction_documents td JOIN transactions t USING(txn_id)"
        " WHERE td.document_id=? AND t.voucher_id=? AND t.posting_state='active'",
        (old_document_id, voucher_id)).fetchall()
    if not old or not any(row["role"] == "voucher" for row in links):
        raise ValidationFailure("scan_changed", "This voucher scan changed. Reload and try again.")
    _require_inbox_document(conn, document_id)
    for link in links:
        conn.execute(
            "UPDATE transaction_documents SET document_id=?"
            " WHERE txn_id=? AND document_id=? AND role=?",
            (document_id, link["txn_id"], old_document_id, link["role"]))
    conn.execute(
        "UPDATE receipts SET document_id=?, version=version+1,"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
        " WHERE voucher_id=? AND document_id=? AND status!='void'",
        (document_id, voucher_id, old_document_id))
    draft_row = conn.execute(
        "SELECT draft_json FROM direct_expense_review_drafts WHERE voucher_id=?",
        (voucher_id,)).fetchone()
    if draft_row:
        draft = json.loads(draft_row["draft_json"])
        if draft.get("primary_document_id") == old_document_id:
            draft["primary_document_id"] = document_id
            conn.execute("UPDATE direct_expense_review_drafts SET draft_json=? WHERE voucher_id=?",
                         (json.dumps(draft), voucher_id))
    conn.execute(
        "UPDATE documents SET state='filed', doc_type='voucher', voucher_id=?,"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE document_id=?",
        (voucher_id, document_id))
    # As with inbox deletion, retire the logical document, not its immutable file.
    conn.execute(
        "UPDATE documents SET state='discarded',"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE document_id=?"
        " AND NOT EXISTS (SELECT 1 FROM transaction_documents WHERE document_id=?)"
        " AND NOT EXISTS (SELECT 1 FROM receipts WHERE document_id=?)",
        (old_document_id, old_document_id, old_document_id))
    conn.execute(
        "UPDATE vouchers SET version=version+1,"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?",
        (voucher_id,))
    return {"voucher_id": voucher_id, "document_id": document_id}


def direct_voucher_document(conn, voucher_id):
    row = conn.execute(
        "SELECT td.document_id FROM transaction_documents td JOIN transactions t"
        " USING(txn_id) WHERE t.voucher_id=? AND t.txn_type='expense'"
        " AND t.addendum_id IS NULL AND t.posting_state='active'"
        " AND td.role='voucher' LIMIT 1",
        (voucher_id,)).fetchone()
    return row["document_id"] if row else None


def use_direct_voucher_as_receipt(conn, *, voucher_id, document_id, expected_version):
    """Give the filed original a second role, without numbering a new receipt."""
    voucher = conn.execute(
        "SELECT v.version FROM vouchers v JOIN documents d USING (voucher_id)"
        " WHERE v.voucher_id=? AND v.type='direct_expense' AND v.status IN ('pending','complete')"
        " AND d.document_id=? AND d.doc_type='voucher' AND d.state='filed'",
        (voucher_id, document_id)).fetchone()
    if not voucher or direct_voucher_document(conn, voucher_id) != document_id:
        raise ValidationFailure("scan_changed", "This voucher scan changed. Reload and try again.")
    if voucher["version"] != expected_version:
        raise repo.ConflictError("These records changed. Reload the page before trying again.")

    # Receipts belong to every active allocation, including payments and refunds
    # already added to the voucher. Future addenda inherit these links as usual.
    links = conn.execute(
        "INSERT INTO transaction_documents (txn_id, document_id, role)"
        " SELECT txn_id, ?, 'support' FROM transactions WHERE voucher_id=?"
        " AND txn_type='expense' AND posting_state='active'"
        " ON CONFLICT (txn_id, document_id, role) DO NOTHING",
        (document_id, voucher_id))
    if links.rowcount:
        conn.execute(
            "UPDATE vouchers SET version=version+1, updated_at="
            " strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?", (voucher_id,))
    return {"voucher_id": voucher_id, "document_id": document_id,
            "version": expected_version + int(links.rowcount > 0)}


def attach_direct_expense_voucher(conn, *, voucher_id, expected_version, document_id,
                                  use_voucher_as_receipt=False):
    if not isinstance(use_voucher_as_receipt, bool):
        raise ValidationFailure("bad_receipt_choice", "Confirm the vendor acknowledgment with the checkbox")
    voucher = conn.execute("SELECT type, status FROM vouchers WHERE voucher_id=?",
                           (voucher_id,)).fetchone()
    if not voucher or voucher["type"] != "direct_expense":
        raise ValidationFailure("not_found", "Direct expense not found")
    repo.assert_versions(conn, "vouchers", "voucher_id", [(voucher_id, expected_version)])
    if voucher["status"] != "pending":
        raise ValidationFailure("not_pending", "Expense is not pending review")
    if direct_voucher_document(conn, voucher_id):
        raise ValidationFailure("voucher_already_filed", "This voucher is already filed")
    # Inbox confirmation files immediately, outside the draft editor. Never
    # hide a different signed paper the reviewer already saved there.
    draft = get_direct_draft(conn, voucher_id)
    if draft and draft.get("primary_document_id"):
        raise ValidationFailure("voucher_staged", "Remove the saved voucher in Review first.")
    _require_inbox_document(conn, document_id)
    rows = conn.execute(
        "SELECT txn_id FROM transactions WHERE voucher_id=? AND txn_type='expense'"
        " AND addendum_id IS NULL AND posting_state='active'"
        " AND to_account='UNALLOCATED_EXPENSE'",
        (voucher_id,)).fetchall()
    if not rows:
        raise ValidationFailure("no_sparse", "No payment awaiting coding")
    file_document(conn, document_id, [row["txn_id"] for row in rows], "voucher",
                  roles=("voucher", "support") if use_voucher_as_receipt else ("voucher",),
                  voucher_id=voucher_id)
    conn.execute("UPDATE vouchers SET version=version+1,"
                 " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE voucher_id=?",
                 (voucher_id,))
    return {"voucher_id": voucher_id, "document_id": document_id,
            "version": expected_version + 1, "status": "pending"}


def complete_addendum_document(conn, *, addendum_id, expected_version,
                               document_id) -> dict:
    """Attach the signed paper to exactly one prepared addendum."""
    addendum = conn.execute(
        "SELECT voucher_id, status FROM addenda WHERE addendum_id=?",
        (addendum_id,)).fetchone()
    if not addendum:
        raise ValidationFailure("not_found", "Addendum not found")
    if addendum["status"] != "pending":
        raise ValidationFailure("not_pending", "Addendum is not pending")
    repo.assert_versions(conn, "addenda", "addendum_id",
                         [(addendum_id, expected_version)])
    _require_inbox_document(conn, document_id)
    txns = conn.execute(
        "SELECT txn_id FROM transactions WHERE addendum_id=? AND"
        " posting_state='active' ORDER BY txn_id",
        (addendum_id,)).fetchall()
    if not txns:
        raise ValidationFailure("missing_movement",
                                "Addendum movement not found")
    file_document(conn, document_id, [txn["txn_id"] for txn in txns], "addendum",
                  roles=("voucher",), voucher_id=addendum["voucher_id"])
    conn.execute(
        "UPDATE addenda SET document_id=?, status='complete',"
        " version=version+1, updated_at="
        " strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE addendum_id=?",
        (document_id, addendum_id))
    return {"addendum_id": addendum_id, "document_id": document_id,
            "status": "complete"}


def staged_document_ids(conn, *, except_direct=None, except_paper=None) -> set[str]:
    """Documents saved in a draft but still in the inbox, so the inbox can
    hide them until the draft files or releases them."""
    ids = set()
    for row in conn.execute("SELECT voucher_id, draft_json FROM direct_expense_review_drafts"):
        if row["voucher_id"] == except_direct:
            continue
        draft = load_direct_expense_review(row["draft_json"])
        if not draft:
            continue
        if draft.get("primary_document_id"):
            ids.add(draft["primary_document_id"])
        ids.update(draft.get("receipt_document_ids") or [])
    for row in conn.execute(
            "SELECT draft_json FROM expense_report_drafts"
            " WHERE draft_json LIKE '%\"settlement_papers\"%'"):
        draft = json.loads(row["draft_json"])
        if draft["status"] == "approved":
            continue
        for paper in (draft.get("settlement_papers") or {}).values():
            if paper.get("document_id") and paper["paper_id"] != except_paper:
                ids.add(paper["document_id"])
    return ids


def complete_cash_receipt(conn, *, txn_id, expected_version, document_id, kind):
    """File the required receipt of an exchange or bank withdrawal already
    recorded; never create another movement."""
    txn_type = "bank_withdrawal" if kind == "withdrawal" else "exchange"
    transaction = conn.execute(
        "SELECT txn_type, posting_state FROM transactions WHERE txn_id=?",
        (txn_id,)).fetchone()
    if not transaction or transaction["txn_type"] != txn_type:
        raise ValidationFailure(f"not_{kind}", f"{kind.title()} transaction not found")
    repo.assert_versions(conn, "transactions", "txn_id",
                         [(txn_id, expected_version)])
    if transaction["posting_state"] != "active" or conn.execute(
            "SELECT 1 FROM transaction_documents WHERE txn_id=?"
            " AND role='support'", (txn_id,)).fetchone():
        raise ValidationFailure("not_pending", f"{kind.title()} is not pending review")
    if not document_id:
        raise ValidationFailure("document_required", f"Select the {kind} receipt")
    _require_inbox_document(conn, document_id)
    file_document(conn, document_id, [txn_id], f"{kind}_receipt")
    conn.execute(
        "UPDATE transactions SET version=version+1,"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE txn_id=?",
        (txn_id,))
    return {"txn_id": txn_id, "document_id": document_id,
            "status": "complete"}
