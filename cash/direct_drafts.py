"""Read historical direct-expense drafts as a single payment with receipt documents."""
from __future__ import annotations

import json


DIRECT_DRAFT_FORMAT = 2


def get_direct_draft(conn, voucher_id):
    row = conn.execute(
        "SELECT draft_json FROM direct_expense_review_drafts WHERE voucher_id=?",
        (voucher_id,)).fetchone()
    return load_direct_expense_review(row[0]) if row else None


def load_direct_expense_review(draft_json) -> dict | None:
    """A saved direct-expense draft in the current format (see
    save_direct_expense_review). Older drafts are converted as they are read:
    before format 2 they held "editors" with allocation lines, and format 2
    drafts without "receipt_document_ids" gave each receipt its own row."""
    if not draft_json:
        return None
    draft = json.loads(draft_json)
    if draft.get("format") != DIRECT_DRAFT_FORMAT:
        draft = _direct_draft_from_editors(draft)
    if "receipt_document_ids" not in draft:
        draft = _direct_draft_as_one_payment(draft)
    return draft


def _direct_draft_as_one_payment(draft) -> dict:
    """Receipts leave the rows; several receipt rows become one split row."""
    rows = draft["rows"]
    receipts = [row["document_id"] for row in rows if row.get("document_id")]
    rows = [{key: value for key, value in row.items()
             if key not in ("document_id", "date", "vendor")} for row in rows]
    if len(rows) > 1:
        parts = [{"usd": part["usd"], "mxn": part["mxn"],
                  "receipt_total": part.get("receipt_total"),
                  "purpose": part.get("purpose") or row.get("purpose", ""),
                  "class_code": part.get("class_code"),
                  "expense_account": part.get("expense_account")}
                 for row in rows for part in row["splits"] or [row]]
        totals = [part["receipt_total"] for part in parts
                  if part["receipt_total"] is not None]
        rows = [{"purpose": rows[0].get("purpose", ""),
                 "project": rows[0].get("project", ""),
                 "usd": sum(part["usd"] for part in parts),
                 "mxn": sum(part["mxn"] for part in parts),
                 "receipt_total": sum(totals) if totals else None,
                 "class_code": None, "expense_account": None,
                 "splits": parts}]
    return {**draft, "rows": rows, "receipt_document_ids": receipts}


def _direct_draft_from_editors(draft) -> dict:
    rows = []
    for editor in draft.get("editors") or []:
        lines = editor.get("allocations") or []
        usd = sum(int(line.get("usd_cents") or 0) for line in lines)
        mxn = sum(int(line.get("mxn_centavos") or 0) for line in lines)
        face = "face_mxn_centavos" if usd > 0 > mxn else \
            "face_usd_cents" if mxn > 0 > usd else None

        def total(items):
            return sum(int(item.get(face) or 0) for item in items) or None if face else None

        row = {"document_id": editor.get("document_id"),
               "date": editor.get("receipt_date") or "",
               "vendor": editor.get("receipt_vendor") or "",
               "purpose": editor.get("receipt_description") or
               (lines[0].get("description", "") if lines else ""),
               "project": lines[0].get("project", "") if lines else "",
               "usd": usd, "mxn": mxn, "receipt_total": total(lines),
               "class_code": None, "expense_account": None, "splits": []}
        if len(lines) == 1:
            row.update(class_code=lines[0].get("class_code"),
                       expense_account=lines[0].get("expense_account") or None)
        else:
            row["splits"] = [{
                "usd": int(line.get("usd_cents") or 0), "mxn": int(line.get("mxn_centavos") or 0),
                "receipt_total": total([line]), "purpose": line.get("description", ""),
                "class_code": line.get("class_code"),
                "expense_account": line.get("expense_account") or None} for line in lines]
        rows.append(row)
    return {"format": DIRECT_DRAFT_FORMAT, "rows": rows,
            "primary_document_id": draft.get("primary_document_id"),
            "use_voucher_as_receipt": bool(draft.get("use_voucher_as_receipt"))}
