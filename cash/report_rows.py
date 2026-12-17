"""Cash paperwork and composite purchase logs in the existing report draft.

Optional format-1 JSON fields keep working paper separate from cash postings.
No ledger movement is created until a settlement is approved. Addendum numbers
are reserved in the draft so printed paper never names a different movement.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from . import expense_drafts as drafts
from . import prep, repo, signouts
from .commands import ValidationFailure
from .money import to_minor, to_text
from .repo import ConflictError


def review_started(draft):
    """Corrections remain under review; existing prepared paper also counts."""
    return (
        draft["status"] in ("submitted", "approved")
        or bool(draft["review"]["summary"])
        or bool(draft.get("settlement_papers"))
    )


def require_submission(draft):
    if not review_started(draft):
        raise ValidationFailure(
            "report_not_submitted", "Submit the expense report before settling it"
        )


@dataclass(frozen=True)
class ReportFacts:
    """A single read of a report. Never reused across a financial mutation."""
    draft: dict
    version: int
    replayed: object
    state: dict

    @classmethod
    def read(cls, conn, vid):
        draft, version = drafts.load(conn, vid)
        replayed = repo.replay_projected(conn)
        return cls(draft, version, replayed,
                   signouts.summary(conn, vid, replayed, draft=(draft, version)))


def settlement_facts(conn, voucher_id, *, facts=None):
    facts = facts or ReportFacts.read(conn, voucher_id)
    draft, state = facts.draft, facts.state
    pending = [
        r
        for r in draft["rows"]
        if not r["posted"] and r["kind"] in ("expense", "discrepancy")
    ]
    usd = state["usd_cents"] - sum(r["usd"] for r in pending)
    mxn = state["mxn_centavos"] - sum(r["mxn"] for r in pending)
    # An outstanding positive USD/negative MXN pair represents a currency
    # settlement, not two separate cash payments. Closeouts handles the FX.
    if usd > 0 > mxn:
        amounts = {"positive": (0, 0), "return": (0, 0)}
    else:
        amounts = {
            "positive": (max(-usd, 0), max(-mxn, 0)),
            "return": (max(usd, 0), max(mxn, 0)),
        }
    payload = {
        "rows": [
            {
                k: r.get(k)
                for k in (
                    "id",
                    "usd",
                    "mxn",
                    "date",
                    "vendor",
                    "purpose",
                    "document_id",
                    "splits",
                    "purchases",
                )
            }
            for r in pending
        ],
        "ledger": [state["usd_cents"], state["mxn_centavos"]],
    }
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()
    ).hexdigest()
    return fingerprint, amounts


def settlement_stages(conn, voucher_id, *, facts=None):
    facts = facts or ReportFacts.read(conn, voucher_id)
    draft = facts.draft
    fingerprint, amounts = settlement_facts(conn, voucher_id, facts=facts)
    stages = []
    for kind, (usd, mxn) in amounts.items():
        if not (usd or mxn) and not any(r.get("rounding") == kind and not r["posted"] for r in draft["rows"]):
            continue
        paper = draft.get("settlement_papers", {}).get(kind, {})
        status = (
            "calculated"
            if not paper
            else "outdated"
            if paper["fingerprint"] != fingerprint
            else "filed"
            if paper.get("document_id")
            else "prepared"
        )
        if status == "filed":
            try:
                prep._require_inbox_document(conn, paper["document_id"], paper=paper["paper_id"])
            except ValidationFailure:
                # The same paper can be scanned again. Never offer the missing
                # copy as signed evidence, or accept it during approval.
                status = "prepared"
                paper = {**paper, "document_id": None}
        stages.append(
            {
                **paper,
                "kind": kind,
                "status": status,
                "usd": to_text(usd),
                "mxn": to_text(mxn),
            }
        )
    return stages


def prepare_settlement(conn, voucher_id, kind, *, date, approver_name=""):
    if kind not in ("positive", "return"):
        raise ValidationFailure("bad_kind", "Unknown settlement kind")
    facts = ReportFacts.read(conn, voucher_id)
    draft, version = facts.draft, facts.version
    drafts._editable(conn, voucher_id, draft, admin=True, state=facts.state)
    require_submission(draft)
    try:
        from datetime import date as calendar_date

        calendar_date.fromisoformat(date)
    except (TypeError, ValueError) as exc:
        raise ValidationFailure("bad_date", "Enter a valid settlement date") from exc
    fingerprint, amounts = settlement_facts(conn, voucher_id, facts=facts)
    if not any(amounts[kind]) and not any(r.get("rounding") == kind and not r["posted"] for r in draft["rows"]):
        raise ValidationFailure("bad_amount", "No settlement required")
    current = draft.get("settlement_papers", {}).get(kind)
    # Retrying preparation must not keep allocating a different paper number.
    if current and current["fingerprint"] == fingerprint:
        return current
    paper_id, seq = prep._next_addendum(conn, voucher_id, kind)
    paper = {
        "paper_id": paper_id,
        "fingerprint": fingerprint,
        "document_id": None,
        "date": date,
        "approver_name": approver_name,
    }
    draft.setdefault("settlement_papers", {})[kind] = paper
    draft["last_settlement_seq"] = seq
    drafts._store(conn, voucher_id, draft, version)
    return paper


def file_settlement(conn, voucher_id, kind, document_id, *, expected_paper_id=None):
    facts = ReportFacts.read(conn, voucher_id)
    draft, version = facts.draft, facts.version
    drafts._editable(conn, voucher_id, draft, admin=True, state=facts.state)
    fingerprint, _ = settlement_facts(conn, voucher_id, facts=facts)
    paper = draft.get("settlement_papers", {}).get(kind)
    if not paper or paper["fingerprint"] != fingerprint:
        raise ValidationFailure(
            "paperwork_needed", "Generate current settlement paperwork first"
        )
    if expected_paper_id is not None and paper["paper_id"] != expected_paper_id:
        raise ConflictError("These records changed. Reload the page before trying again.")
    if paper.get("document_id") not in (None, document_id):
        current = settlement_stages(conn, voucher_id, facts=facts)
        if any(s["kind"] == kind and s["status"] == "filed" for s in current):
            raise ConflictError("These records changed. Reload the page before trying again.")
    prep._require_inbox_document(conn, document_id, paper=paper["paper_id"])
    doc = conn.execute(
        "SELECT voucher_id FROM documents WHERE document_id=?", (document_id,)
    ).fetchone()
    if doc["voucher_id"] not in (None, voucher_id):
        raise ValidationFailure(
            "bad_document", "That document belongs to another report"
        )
    paper["document_id"] = document_id
    conn.execute(
        "UPDATE documents SET voucher_id=? WHERE document_id=?",
        (voucher_id, document_id),
    )
    drafts._store(conn, voucher_id, draft, version)


def calculated_settlement(conn, voucher_id, *, date, resolution_note="", facts=None):
    stages = settlement_stages(conn, voucher_id, facts=facts)
    if any(s["status"] != "filed" for s in stages):
        raise ValidationFailure(
            "paperwork_needed",
            "File current signed settlement paperwork before approval",
        )
    amounts = {"return": (0, 0), "positive": (0, 0)}
    papers = {}
    for stage in stages:
        amounts[stage["kind"]] = (to_minor(stage["usd"], "USD"), to_minor(stage["mxn"], "MXN"))
        papers[stage["kind"]] = {
            "paper_id": stage["paper_id"],
            "document_id": stage["document_id"],
        }
    return {
        "date": date,
        "confirmed": True,
        "return_usd_cents": amounts["return"][0],
        "return_mxn_centavos": amounts["return"][1],
        "reimburse_usd_cents": amounts["positive"][0],
        "reimburse_mxn_centavos": amounts["positive"][1],
        "resolution_note": resolution_note,
        "settlement_papers": papers,
    }


def purchase_log(draft):
    return next((r for r in draft["rows"] if "purchases" in r), None)


def clean_purchases(items):
    if not isinstance(items, list) or len(items) > 100:
        raise ValidationFailure("bad_purchases", "Enter at most 100 purchases")
    result = []
    for item in items:
        if not isinstance(item, dict) or set(item) - {
            "date",
            "vendor",
            "purpose",
            "usd",
            "mxn",
        }:
            raise ValidationFailure("bad_purchases", "Invalid purchase fields")
        day = str(item.get("date") or "")
        if day:
            try:
                date.fromisoformat(day)
            except ValueError as exc:
                raise ValidationFailure(
                    "bad_date", "Enter a valid purchase date"
                ) from exc
        usd, mxn = (to_minor(item.get(k) or "0", k.upper()) for k in ("usd", "mxn"))
        if usd < 0 or mxn < 0:
            raise ValidationFailure("bad_amount", "Enter positive purchase amounts")
        vendor, purpose = (
            str(item.get("vendor") or "").strip(),
            str(item.get("purpose") or "").strip(),
        )
        if len(vendor) > 120 or len(purpose) > 200:
            raise ValidationFailure("bad_purchases", "Purchase details are too long")
        result.append(
            {
                "date": day,
                "vendor": vendor,
                "purpose": purpose,
                "usd": to_text(usd),
                "mxn": to_text(mxn),
            }
        )
    return result


def save_log(conn, voucher_id, *, admin, data, document_id=None, deleting=False):
    draft, version = drafts.load(conn, voucher_id)
    drafts._editable(conn, voucher_id, draft, admin=admin)
    row = purchase_log(draft)
    # A stale editor must not recreate a deleted log or attach a signature
    # to its replacement, which can have the same revision number.
    checking_rev = "rev" in data or (row and "items" in data)
    if (checking_rev and (not row or data.get("rev") != row["rev"])) or (
            "row_id" in data and (not row or data["row_id"] != row["id"])):
        raise ConflictError("This purchase log changed on another screen; reload it")
    if deleting:
        if not row:
            raise ValidationFailure("not_found", "Purchase log not found")
        return drafts.delete_row(
            conn,
            voucher_id=voucher_id,
            row_id=row["id"],
            expected_rev=row["rev"],
            admin=admin,
        )
    created = row is None
    if created:
        if any(r.get("document_kind") == "log" for r in draft["rows"]):
            raise ValidationFailure("one_log", "This report already has a purchase log")
        row = drafts._new_row("expense")
        row.update(
            purchases=[],
            date=date.today().isoformat(),
            purpose="Purchase log",
            no_receipt_reason="Lost receipts",
        )
        draft["rows"].append(row)
    if row["posted"]:
        raise ValidationFailure("row_approved", "This purchase log is approved")
    fields = {}
    if "items" in data:
        items = clean_purchases(data["items"])
        changed = items != row["purchases"]
        if changed and row["document_id"]:
            fields["document_id"] = None
        row["purchases"] = items
        fields.update(
            usd=sum(to_minor(i["usd"], "USD") for i in items),
            mxn=sum(to_minor(i["mxn"], "MXN") for i in items),
            date=next((i["date"] for i in items if i["date"]), row["date"]),
            class_code=data.get("class_code") or None,
            expense_account=data.get("expense_account") or None,
        )
    if document_id:
        fields.update(document_id=document_id, document_kind="log")
    drafts._apply(conn, voucher_id, draft, row, fields, admin=admin)
    drafts._one_log(draft)
    if not created:
        row["rev"] += 1
    drafts._touch(draft)
    drafts._store(conn, voucher_id, draft, version)
    return {"row_id": row["id"]}


def validate_purchases(row):
    if "purchases" not in row:
        return
    if not row["purchases"]:
        raise ValidationFailure(
            "bad_purchases", "Add at least one purchase to the purchase log"
        )
    if (
        sum(to_minor(i["usd"], "USD") for i in row["purchases"]) != row["usd"]
        or sum(to_minor(i["mxn"], "MXN") for i in row["purchases"]) != row["mxn"]
    ):
        raise ValidationFailure("bad_purchases", "Purchase totals do not match the log")
    for item in row["purchases"]:
        if not item["date"] or not item["vendor"] or not item["purpose"]:
            raise ValidationFailure(
                "bad_purchases", "Complete each purchase date, vendor and description"
            )
        if not (to_minor(item["usd"], "USD") or to_minor(item["mxn"], "MXN")):
            raise ValidationFailure(
                "bad_amount", "Enter the amount spent for each purchase"
            )


def _settled_balance(balance, stages):
    """The report total after the current prepared cash return/reimbursement
    rows. An unprepared or outdated stage is only a proposal and does not reduce
    the remaining amount; once its current paper exists, it is a row like any
    other in the report."""
    usd, mxn = balance["usd"], balance["mxn"]
    for stage in stages:
        if not stage.get("paper_id") or stage["status"] == "outdated":
            continue
        sign = -1 if stage["kind"] == "return" else 1
        usd += sign * to_minor(stage["usd"], "USD")
        mxn += sign * to_minor(stage["mxn"], "MXN")
    return {"usd": to_text(usd), "mxn": to_text(mxn),
            "balanced": not (usd or mxn),
            "implied_exchange": balance["implied_exchange"]}


def matched_scans(conn, voucher_id):
    """Available QR suggestions, shared by the report and attachment commands."""
    reserved = prep.staged_document_ids(conn)
    return [dict(row) for row in conn.execute(
        "SELECT d.document_id, d.display_name, d.page_count, q.review_kind, q.detected_id"
        " FROM documents d JOIN document_qr q USING(document_id)"
        " WHERE q.voucher_id=? AND q.status='matched' AND d.state='inbox'"
        " ORDER BY d.created_at, d.document_id", (voucher_id,))
        if row["document_id"] not in reserved]


def view(conn, voucher_id, *, document, admin=False, facts=None, scans=()):
    """Shared read-only row facts; document URLs remain voucher scoped."""
    facts = facts or ReportFacts.read(conn, voucher_id)
    draft = facts.draft
    by_reference = {scan["detected_id"]: scan["document_id"] for scan in scans}

    def matched(code):
        return document(by_reference.get(code))

    stages = settlement_stages(conn, voucher_id, facts=facts)
    for stage in stages:
        stage["document"] = document(stage.get("document_id"))
        stage["filename"] = (stage["document"] or {}).get("display_name", "")
        stage["matched_document"] = matched(stage.get("paper_id")) if stage["status"] == "prepared" else None
    vouchers = [
        document(r["document_id"])
        for r in conn.execute(
            "SELECT DISTINCT td.document_id FROM transaction_documents td JOIN transactions t USING(txn_id)"
            " WHERE t.voucher_id=? AND t.txn_type='signout' AND td.role='voucher' AND t.posting_state='active'",
            (voucher_id,),
        )
    ]
    reimbursed = (facts.state.get("closeout") or {}).get(
        "reimbursement_addendum_id"
    )
    advances = []
    for row in conn.execute(
        "SELECT a.*,t.date,t.txn_id,t.same_day_seq,t.usd_cents,t.mxn_centavos FROM addenda a"
        " JOIN transactions t ON t.addendum_id=a.addendum_id"
        " WHERE a.voucher_id=? AND t.posting_state='active' ORDER BY a.seq",
        (voucher_id,),
    ):
        advances.append(
            {
                "addendum_id": row["addendum_id"],
                "txn_id": row["txn_id"],
                "same_day_seq": row["same_day_seq"],
                "kind": row["kind"],
                "status": row["status"],
                "date": row["date"],
                "reason": row["reason"],
                "document_id": row["document_id"],
                "document": document(row["document_id"]),
                "usd": to_text(row["usd_cents"]),
                "mxn": to_text(row["mxn_centavos"]),
                "settlement": row["addendum_id"] == reimbursed,
            }
        )
    row = purchase_log(draft)
    log = None
    if row:
        log = {
            "row_id": row["id"],
            "items": row["purchases"],
            "rev": row["rev"],
            "posted": row["posted"],
            "class_code": row["class_code"],
            "expense_account": row["expense_account"],
            "document": document(row["document_id"]),
            "usd": to_text(row["usd"]),
            "mxn": to_text(row["mxn"]),
            "matched_document": matched(f"{voucher_id}-log"),
        }

    for advance in advances:
        advance["matched_document"] = matched(advance["addendum_id"])
    balance = drafts.balance(
        conn,
        voucher_id,
        {
            **draft,
            "rows": [
                r for r in draft["rows"] if r["kind"] in ("expense", "discrepancy")
            ],
        }, facts.replayed,
    )
    settled = _settled_balance(balance, stages)
    reviewing = review_started(draft)
    can_submit = not facts.state["read_only"] and draft["status"] != "submitted"
    submission = outstanding(conn, facts, stages, advances, False) if can_submit else []
    approval = outstanding(conn, facts, stages, advances, True) if admin else []
    return {
        "log": log,
        "balance": {
            "usd": to_text(balance["usd"]),
            "mxn": to_text(balance["mxn"]),
            "balanced": balance["balanced"],
            "implied_exchange": balance["implied_exchange"],
        },
        "settled_balance": settled,
        "voucher_candidate": matched(voucher_id),
        "voucher_documents": vouchers,
        "advances": advances,
        "settlement_review": reviewing,
        "stages": stages if admin and reviewing else [],
        "submission": {"available": can_submit, "requirements": submission},
        "approval": {"available": admin and reviewing and not facts.state["read_only"],
                     "requirements": approval},
        "ready": admin and reviewing and not facts.state["read_only"]
        and not approval and all(s["status"] == "filed" for s in stages)
        and (settled["balanced"] or settled["implied_exchange"]),
    }


def timeline(activity, rows, cash):
    """Keys into the report, in ledger order followed by undated working paper."""
    received = [item for item in activity if item["kind"] in ("signout", "addendum")
                and (to_minor(item["usd"], "USD") > 0 or to_minor(item["mxn"], "MXN") > 0)]
    cash["received"] = {k: to_text(sum(to_minor(item[k], k) for item in received))
                        for k in ("usd", "mxn")}
    initial = next((a for a in activity if a["kind"] == "signout"), None)
    cash["initial"] = initial
    movements = {a["receipt_id"]: a for a in activity if a["receipt_id"]}
    entries = []

    def add(item, **key):
        sequence = item.get("same_day_seq")
        entries.append(((item.get("date") or "9999-99-99",
                         sequence if sequence is not None else float("inf")), key))

    if initial:
        add(initial, cash="voucher")
    for advance in cash["advances"]:
        add(advance, cash=advance["addendum_id"])
    for row in rows:
        if row["kind"] == "expense" and "purchases" not in row:
            add(movements.get(row["receipt_reference"], row), row_id=row["id"])
    for stage in cash["stages"]:
        add({}, cash=stage["kind"])
    if cash["log"]:
        add({}, cash="log")
    for row in rows:
        if row["kind"] == "discrepancy":
            add({}, cash=f"lost:{row['id']}")
    return [key for _, key in sorted(entries, key=lambda entry: entry[0])]


def outstanding(conn, facts, stages, advances, admin):
    """Name the actionable blocker for each entry, at the viewer's permission level."""
    draft, state = facts.draft, facts.state
    if state["read_only"] or (not admin and draft["status"] == "submitted"):
        return []
    needs = []

    def need(code, reference, **target):
        needs.append({"code": code, "reference": reference, **target})

    for n, row in enumerate(draft["rows"], 1):
        if row["status"] == "approved":
            continue
        if not admin and row.get("purchases") == [] and not (row["usd"] or row["mxn"]):
            continue  # submission drops unused logs
        try:
            drafts.check_row(conn, state["voucher_id"], row, n, approval=admin, draft=draft)
        except ValidationFailure as exc:
            if exc.code == "paperwork_needed" and row.get("rounding"):
                continue  # the settlement stage below is the actionable item
            target = ({"cash": "log"} if "purchases" in row else
                      {"cash": f"lost:{row['id']}"} if row["kind"] == "discrepancy" else
                      {"row_id": row["id"]})
            need(exc.code, exc.fields.get("reference", ""), **target)
    if admin:
        vid = state["voucher_id"]
        if not state["has_voucher"]:
            need("voucher", vid, cash="voucher")
        for advance in advances:
            if advance["status"] != "complete" or not advance["document_id"]:
                need("addendum", advance["addendum_id"], cash=advance["addendum_id"])
        for row in repo.pending_exchanges(conn):
            if row["from_account"] == vid:
                need("exchange", f"Txn-{row['txn_id']}", url=f"/review?item=exchange:{row['txn_id']}")
        if review_started(draft):
            for stage in stages:
                if stage["status"] != "filed":
                    need(stage["status"], stage.get("paper_id", ""), cash=stage["kind"])
    return needs
