"""Review desk API and correctable-history integration coverage."""

from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from cash import repo
from cash.commands import run_command
from cash.db import connect
from cash.prep import (create_opening, prepare_addendum,
                       prepare_direct_expense, prepare_signout)
from app_factory import create_app


def sid():
    return str(uuid.uuid4())


def new_signout(conn, **fields):
    """Prepare a signout for Ana on 2026-08-02 unless the fields say otherwise."""
    submission = sid()
    values = {"date": "2026-08-02", "seq_no": 0, "recipient": "Ana", "notes": "", **fields}
    return run_command(conn, submission, "prepare_signout",
                       lambda c: prepare_signout(c, submission_id=submission, **values))


@pytest.fixture
def conn(app):
    connection = connect(Path(app.config["DATA_ROOT"]) / "cash.db")
    yield connection
    connection.close()


def opening(conn):
    return run_command(
        conn, sid(), "opening",
        lambda c: create_opening(c, submission_id=sid(), date="2026-08-01",
                                 usd_cents=1000_00,
                                 mxn_centavos=1550_00,
                                 assigned_rate_milli=15500))


def document(conn, name):
    conn.execute(
        "INSERT INTO documents (document_id, rel_path, sha256, size_bytes,"
        " page_count, state) VALUES (?, ?, ?, 100, 1, 'inbox')",
        (name, f"documents/{name}.pdf", f"hash-{name}"))
    return name


def post(client, csrf, url, body):
    return client.post(url, json=body, headers={"X-CSRF": csrf})


def test_first_login_leads_to_separate_starting_cash_and_donation_pages(
        client, conn):
    login = client.post("/api/login", json={"password": "x"})
    login_data = login.get_json()["data"]
    assert login_data["next_url"] == "/setup"
    assert client.get("/").location == "/setup"
    assert client.get("/login").location == "/setup"
    assert "Set starting cash" in client.get("/setup").get_data(as_text=True)
    assert client.get("/donation").location == "/setup"

    created = client.post("/api/entries/opening", json={
        "submission_id": sid(), "date": "2026-09-01",
        "usd": "100.00", "mxn": "1550.00",
        "assigned_rate_milli": 15500, "notes": "Starting count",
    }, headers={"X-CSRF": login_data["csrf"]})
    assert created.status_code == 200, created.get_json()
    assert client.get("/setup").location == "/ledger"
    assert "Record a cash donation" in client.get(
        "/donation").get_data(as_text=True)
    new_transaction = client.get("/transactions/new").get_data(as_text=True)
    assert 'href="/donation"' in new_transaction
    assert "What happened?" not in new_transaction
    assert "Who and why" not in new_transaction
    assert "Notes for staff" not in new_transaction
    assert "Currency exchange" in new_transaction
    assert "Bank withdrawal" in new_transaction

    donated = client.post("/api/entries/donation", json={
        "submission_id": sid(), "date": "2026-09-01",
        "usd": "0", "mxn": "775.00", "notes": "Donation",
    }, headers={"X-CSRF": login_data["csrf"]})
    assert donated.status_code == 200, donated.get_json()
    safe = repo.replay_projected(conn).states["SAFE"]
    assert safe.mxn == 2325_00
    assert safe.basis == 150


def test_new_transaction_entry_api_records_withdrawal_and_exchange(
        client, conn, csrf):
    opening(conn)

    withdrawal = post(client, csrf, "/api/entries/withdrawal", {
        "submission_id": sid(), "date": "2026-09-01",
        "usd": "50.00", "notes": "ATM",
    })
    assert withdrawal.status_code == 200, withdrawal.get_json()
    withdrawal_id = withdrawal.get_json()["data"]["txn_ids"][0]
    withdrawal_row = conn.execute(
        "SELECT * FROM transactions WHERE txn_id=?", (withdrawal_id,)
    ).fetchone()
    assert (withdrawal_row["txn_type"], withdrawal_row["from_account"],
            withdrawal_row["to_account"], withdrawal_row["usd_cents"],
            withdrawal_row["notes"]) == (
                "bank_withdrawal", "BANK", "SAFE", 5000, "ATM")

    exchange = post(client, csrf, "/api/entries/exchange", {
        "submission_id": sid(), "date": "2026-09-01",
        "source_account": "SAFE", "usd": "20.00", "mxn": "400.00",
        "notes": "Exchange counter",
    })
    assert exchange.status_code == 200, exchange.get_json()
    exchange_id = exchange.get_json()["data"]["txn_ids"][0]
    exchange_row = conn.execute(
        "SELECT * FROM transactions WHERE txn_id=?", (exchange_id,)
    ).fetchone()
    assert (exchange_row["txn_type"], exchange_row["from_account"],
            exchange_row["to_account"], exchange_row["usd_cents"],
            exchange_row["mxn_centavos"], exchange_row["notes"]) == (
                "exchange", "SAFE", "FX_COUNTERPARTY", 2000, -40000,
                "Exchange counter")


@pytest.mark.parametrize("kind", ["exchange", "withdrawal"])
def test_cash_receipt_review_files_without_changing_cash(
        client, conn, csrf, kind):
    opening(conn)
    created = post(client, csrf, f"/api/entries/{kind}", {
        "submission_id": sid(), "date": "2026-09-01",
        "source_account": "SAFE", "usd": "20", "mxn": "400",
        "notes": "Exchange counter",
    }).get_json()["data"]
    txn_id = created["txn_ids"][0]
    balances_before = repo.replay_projected(conn).states
    rows_before = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert len(work) == 1
    assert (work[0]["kind"], work[0]["id"], work[0]["badges"]) == (
        kind, str(txn_id), ["Needs receipt"])
    assert client.get(f"/transactions/{txn_id}").location == (
        f"/review?item={kind}:{txn_id}")
    detail = client.get(f"/api/review/item/{kind}/{txn_id}").get_json()["data"]
    version = detail["transaction"]["version"]
    assert client.get(f"/api/ledger/{txn_id}").get_json()["data"][
        "transaction"]["incomplete"] is True
    ledger = client.get(f"/api/ledger?type={'exchange' if kind == 'exchange' else 'bank_withdrawal'}").get_json()["data"]
    assert ledger["transactions"][0]["incomplete"] is True
    url = f"/api/review/{kind}/{txn_id}/complete"
    missing = post(client, csrf, url, {
        "submission_id": sid(), "expected_version": version})
    assert missing.get_json()["error"]["code"] == "document_required"
    document(conn, "exchange-receipt")
    body = {"submission_id": sid(), "expected_version": version,
            "document_id": "exchange-receipt"}
    completed = post(client, csrf, url, body)
    assert completed.status_code == 200, completed.get_json()
    assert post(client, csrf, url, body).get_json() == completed.get_json()
    assert client.get("/api/review/worklist").get_json()["data"]["items"] == []
    assert client.get("/api/documents/inbox").get_json()["data"]["documents"] == []
    assert client.get(f"/transactions/{txn_id}").location == f"/ledger?txn={txn_id}"
    detail = client.get(f"/api/ledger/{txn_id}").get_json()["data"]
    assert detail["transaction"]["incomplete"] is False
    assert detail["transaction"]["version"] == version + 1
    assert [(doc["document_id"], doc["role"], doc["doc_type"])
            for doc in detail["documents"]] == [
        ("exchange-receipt", "support", f"{kind}_receipt")]
    assert repo.replay_projected(conn).states == balances_before
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == rows_before


# Exchange and withdrawal share one review path; only the type check differs.
@pytest.mark.parametrize("kind,case,code", [
    ("exchange", "missing_document", "document_unavailable"),
    ("exchange", "filed_document", "document_unavailable"),
    ("exchange", "stale_version", "conflict"),
    ("exchange", "void_transaction", "not_pending"),
    ("exchange", "wrong_type", "wrong_type"),
    ("exchange", "already_reviewed", "not_pending"),
    ("withdrawal", "wrong_type", "wrong_type"),
])
def test_cash_receipt_review_rejects_invalid_filing_atomically(
        client, conn, csrf, case, code, kind):
    if code == "wrong_type":
        code = f"not_{kind}"
    opening(conn)
    created = post(client, csrf, f"/api/entries/{kind}", {
        "submission_id": sid(), "date": "2026-09-01",
        "usd": "20", "mxn": "400",
    }).get_json()["data"]
    txn_id = created["txn_ids"][0]
    version = 1
    if case != "missing_document":
        document(conn, "exchange-receipt")
    if case == "filed_document":
        conn.execute("UPDATE documents SET state='filed'")
    elif case == "stale_version":
        conn.execute("UPDATE transactions SET version=2 WHERE txn_id=?", (txn_id,))
    elif case == "void_transaction":
        conn.execute("UPDATE transactions SET posting_state='void' WHERE txn_id=?",
                     (txn_id,))
        assert client.get("/api/review/worklist").get_json()["data"]["items"] == []
        assert client.get(f"/api/ledger/{txn_id}").get_json()["data"][
            "transaction"]["incomplete"] is False
    elif case == "wrong_type":
        txn_id = conn.execute(
            "SELECT txn_id FROM transactions WHERE txn_type='opening'").fetchone()[0]
    elif case == "already_reviewed":
        document(conn, "first-receipt")
        assert post(client, csrf, f"/api/review/{kind}/{txn_id}/complete", {
            "submission_id": sid(), "expected_version": version,
            "document_id": "first-receipt"}).status_code == 200
        version += 1
    before = conn.execute("SELECT COUNT(*) FROM transaction_documents").fetchone()[0]
    result = post(client, csrf, f"/api/review/{kind}/{txn_id}/complete", {
        "submission_id": sid(), "expected_version": version,
        "document_id": "exchange-receipt"})
    assert result.status_code in (422, 409), result.get_json()
    assert result.get_json()["error"]["code"] == code
    assert conn.execute("SELECT COUNT(*) FROM transaction_documents").fetchone()[0] == before
    if case not in ("missing_document", "filed_document"):
        assert conn.execute("SELECT state FROM documents WHERE document_id=?",
                            ("exchange-receipt",)).fetchone()[0] == "inbox"


@pytest.mark.parametrize("kind", ["exchange", "withdrawal"])
def test_cash_transaction_can_be_created_and_reviewed_from_inbox(client, conn, csrf, kind):
    opening(conn)
    document(conn, "exchange-receipt")
    body = {"submission_id": sid(), "date": "2026-09-01", "usd": "20",
            "mxn": "400", "document_id": "exchange-receipt"}
    response = post(client, csrf, f"/api/entries/{kind}", body)
    assert response.status_code == 200, response.get_json()
    assert post(client, csrf, f"/api/entries/{kind}", body).get_json() == response.get_json()
    txn_id = response.get_json()["data"]["txn_ids"][0]
    assert client.get(f"/api/ledger/{txn_id}").get_json()["data"][
        "transaction"]["incomplete"] is False
    assert client.get("/api/review/worklist").get_json()["data"]["items"] == []
    body["submission_id"] = sid()
    rejected = post(client, csrf, f"/api/entries/{kind}", body)
    assert rejected.get_json()["error"]["code"] == "document_unavailable"
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE txn_type=?",
                        ("exchange" if kind == "exchange" else "bank_withdrawal",)).fetchone()[0] == 1


def test_review_page_is_record_workspace_with_document_slide_over(client, csrf):
    response = client.get("/review")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    worklist = page.index('class="work-pane review-sheet-pane"')
    drawer = page.index('class="review-admin-drawer"')
    evidence = page.index('class="evidence-pane document-rail"')
    assert worklist < drawer < evidence
    assert 'aria-labelledby="evidence-heading" aria-hidden="true"' in page
    assert page.index("/static/css/document-inbox.css") < page.index("/static/css/review-layout.css")
    assert 'id="review-drawer"' in page
    assert 'id="open-documents"' in page
    assert 'id="drawer-documents"' in page
    assert 'id="previous-record"' in page
    assert 'id="next-record"' in page
    assert 'id="need-filter"' in page
    for option in ("All needs", "Documents", "Codes"):
        assert option in page
    assert '<kbd title="Keyboard shortcut" data-i18n-title>f</kbd>' in page
    assert 'id="close-review-drawer"' in page
    assert 'class="decision-pane"' not in page
    assert 'id="document-viewer"' not in page
    assert "Details" in page
    assert "Rows" in page
    assert "Transactions" in page
    assert "Expense reports" in page
    assert "New transaction" in page
    assert 'href="/review" aria-current="page">' in page
    assert 'data-nav-count="review"' in page
    assert 'data-nav-count="inbox"' in page
    for label in ("Review", "Capture", "Ledger", "Reports"):
        assert label in page
    assert 'value="inbox_document"' not in page


def test_inbox_documents_stay_in_rail_not_open_rows(conn, client, csrf):
    document(conn, "unmatched-receipt")

    inbox = client.get("/api/documents/inbox").get_json()["data"]["documents"]
    assert [item["document_id"] for item in inbox] == ["unmatched-receipt"]
    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert all(item["kind"] != "inbox_document" for item in work)


def test_review_options_suggest_existing_projects(conn, client, csrf):
    opening(conn)
    conn.execute(
        "UPDATE transactions SET project='FIELD_TEAM' WHERE txn_type='opening'")

    options = client.get("/api/review/options").get_json()["data"]
    assert options["projects"] == ["FIELD_TEAM"]
    assert options["cash_accounts"][0]["account_id"] == "SAFE"


def test_new_exchange_defaults_to_cash_from_safe(client, conn, csrf):
    opening(conn)
    new_signout(conn, purpose="Travel", usd_cents=10_00)

    page = client.get("/transactions/new").get_data(as_text=True)
    source_select = page.split('name="source_account"', 1)[1].split(
        "</select>", 1)[0]
    assert '<option value="SAFE" selected>' in source_select


def printed_tokens(response):
    match = re.search(r'<script id="tokens"[^>]*>(.*?)</script>',
                      response.get_data(as_text=True), re.DOTALL)
    assert match
    return json.loads(match.group(1))


@pytest.mark.parametrize("usd,mxn", [("20.00", ""), ("", "150.00"), ("600.00", "400.00")])
def test_direct_voucher_records_only_authorized_amounts(conn, client, csrf, usd, mxn):
    opening(conn)
    result = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense", "date": "2026-08-02",
        "recipient": "Contractor", "purpose": "Repairs", "usd": usd, "mxn": mxn})
    assert result.status_code == 200, result.get_json()
    vid = result.get_json()["data"]["voucher_id"]
    voucher = conn.execute("SELECT * FROM vouchers WHERE voucher_id=?", (vid,)).fetchone()
    assert (voucher["authorized_usd_cents"] or 0) == round(float(usd or 0) * 100)
    assert (voucher["authorized_mxn_centavos"] or 0) == round(float(mxn or 0) * 100)
    item = next(row for row in client.get("/api/review/worklist").get_json()["data"]["items"] if row["id"] == vid)
    assert item["receipt"] is None
    tokens = printed_tokens(client.get(result.get_json()["data"]["print_url"]))
    assert tokens["USD"] == usd and tokens["MXN"] == mxn
    assert tokens["VENDOR"] == "Contractor" and tokens["SIGNOUT_RECIPIENT"] == ""


def test_voucher_rejects_unknown_inputs(conn, client, csrf):
    opening(conn)
    result = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense", "date": "2026-08-02",
        "recipient": "Vendor", "purpose": "Supplies", "usd": "20", "face_value": "20"})
    assert result.status_code == 422
    assert result.get_json()["error"]["code"] == "unknown_fields"
    assert conn.execute("SELECT COUNT(*) FROM vouchers").fetchone()[0] == 0


def test_mixed_direct_receipt_keeps_both_faces_on_final_row(
        conn, client, csrf):
    opening(conn)
    conn.execute(
        "INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense",
        "date": "2026-08-02", "recipient": "Contractor",
        "purpose": "Repairs", "notes": "",
        "usd": "600.00", "mxn": "400.00",
    })
    voucher_id = prepared.get_json()["data"]["voucher_id"]
    pending_rows = client.get(
        "/api/ledger").get_json()["data"]["transactions"]
    pending_row = next(
        row for row in pending_rows if row["voucher_id"] == voucher_id
        and row["posting_state"] == "active")
    assert pending_row["incomplete"] is True
    document(conn, "mixed-voucher")
    completed = post(client, csrf,
                     f"/api/review/direct-expense/{voucher_id}/complete", {
        "submission_id": sid(), "expected_version": 1,
        "voucher_document_id": "mixed-voucher",
        "rows": [{"expense_account": "EXP_SUPPLIES", "class_code": "GENERAL",
                  "usd": "600.00", "mxn": "400.00", "purpose": "Repairs"}],
    })
    assert completed.status_code == 200, completed.get_json()
    # Paid in both currencies with no change: no receipt total is needed.
    row = conn.execute(
        "SELECT receipt_face_usd_cents, receipt_face_mxn_centavos FROM transactions"
        " WHERE voucher_id=? AND posting_state='active'", (voucher_id,)
    ).fetchone()
    assert dict(row) == {"receipt_face_usd_cents": None,
                         "receipt_face_mxn_centavos": None}
    completed_rows = client.get(
        "/api/ledger").get_json()["data"]["transactions"]
    [payment] = [row for row in completed_rows if row["voucher_id"] == voucher_id]
    assert (payment["txn_id"], payment["posting_state"]) == (pending_row["txn_id"], "active")
    assert payment["incomplete"] is True
    assert payment["missing_receipt"] is True


def test_direct_expense_is_one_payment_with_numbered_receipts(
        conn, client, csrf):
    opening(conn)
    conn.execute(
        "INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense",
        "date": "2026-08-02", "recipient": "Contractor",
        "purpose": "Labor, supplies, and gas", "notes": "",
        "usd": "0", "mxn": "185.00",
    }).get_json()["data"]
    voucher_id = prepared["voucher_id"]
    for name in ("voucher", "supplies", "gas"):
        document(conn, name)
    body = {"submission_id": sid(), "expected_version": 1,
            "voucher_document_id": "voucher", "use_voucher_as_receipt": True,
            "receipt_document_ids": ["supplies", "gas"],
            "rows": [{"purpose": "Labor, supplies, and gas", "mxn": "185.00",
                      "expense_account": "EXP_PROGRAMS", "class_code": "GENERAL"}]}

    rejected = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/complete",
                    {**body, "receipt_document_ids": ["supplies", "voucher"]})
    assert rejected.status_code == 422
    assert rejected.get_json()["error"]["code"] == "duplicate_document"
    old_shape = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/complete",
                     {**body, "rows": [{**body["rows"][0], "document_id": "gas"}]})
    assert old_shape.status_code == 422

    response = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/complete", body)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["receipt_ids"] == [
        f"{voucher_id}-R1", f"{voucher_id}-R2"]

    active = conn.execute(
        "SELECT txn_id, receipt_id, mxn_centavos FROM transactions"
        " WHERE voucher_id=? AND posting_state='active'", (voucher_id,)).fetchall()
    assert [(row["receipt_id"], row["mxn_centavos"]) for row in active] == [(None, 185_00)]
    documents = [tuple(row) for row in conn.execute(
        "SELECT document_id, role FROM transaction_documents WHERE txn_id=?"
        " ORDER BY document_id, role", (active[0]["txn_id"],))]
    assert documents == [("gas", "support"), ("supplies", "support"),
                         ("voucher", "support"), ("voucher", "voucher")]
    receipts = [tuple(row) for row in conn.execute(
        "SELECT receipt_id, document_id, usd_paid_cents, mxn_paid_centavos,"
        " face_mxn_centavos FROM receipts WHERE voucher_id=? ORDER BY seq",
        (voucher_id,))]
    assert receipts == [(f"{voucher_id}-R1", "supplies", 0, 0, None),
                        (f"{voucher_id}-R2", "gas", 0, 0, None)]
    assert {row[0]: row[1] for row in conn.execute(
        "SELECT document_id, doc_type FROM documents")} == {
        "voucher": "voucher", "supplies": "receipt", "gas": "receipt"}
    detail = client.get(f"/api/ledger/{active[0]['txn_id']}").get_json()["data"]
    assert sorted((d["reference"], d["role"]) for d in detail["documents"]) == [
        (voucher_id, "support"), (voucher_id, "voucher"),
        (f"{voucher_id}-R1", "support"), (f"{voucher_id}-R2", "support")]

    document(conn, "late")
    late = post(client, csrf, f"/api/ledger/{active[0]['txn_id']}/receipts",
                {"submission_id": sid(), "document_id": "late"})
    assert late.status_code == 200, late.get_json()
    assert late.get_json()["data"]["receipt_id"] == f"{voucher_id}-R3"
    assert tuple(conn.execute(
        "SELECT state, doc_type, voucher_id FROM documents WHERE document_id='late'"
    ).fetchone()) == ("filed", "receipt", voucher_id)
    again = post(client, csrf, f"/api/ledger/{active[0]['txn_id']}/receipts",
                 {"submission_id": sid(), "document_id": "late"})
    assert again.get_json()["error"]["code"] == "document_unavailable"


def test_direct_expense_draft_keeps_receipts_beside_the_payment(
        conn, client, csrf):
    opening(conn)
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense",
        "date": "2026-08-02", "recipient": "Contractor",
        "purpose": "Labor", "notes": "", "usd": "20.00", "mxn": "0",
    }).get_json()["data"]
    voucher_id = prepared["voucher_id"]
    document(conn, "gas")
    saved = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "use_voucher_as_receipt": True, "receipt_document_ids": ["gas"],
        "rows": [{"purpose": "Labor", "usd": "20.00"}]})
    assert saved.status_code == 200, saved.get_json()
    detail = client.get(
        f"/api/review/item/direct_expense/{voucher_id}").get_json()["data"]
    draft = detail["review_draft"]
    assert draft["format"] == 2
    assert draft["receipt_document_ids"] == ["gas"]
    assert draft["use_voucher_as_receipt"] is True
    assert [row["usd"] for row in draft["rows"]] == ["20.00"]


def test_direct_expense_draft_hides_staged_documents_from_the_inbox(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    document(conn, "voucher")
    document(conn, "receipt")
    rows = [{"purpose": "Labor", "usd": "20"}]
    url = f"/api/review/direct-expense/{vid}/draft"
    saved = post(client, csrf, url, {
        "submission_id": sid(), "expected_version": 1,
        "primary_document_id": "voucher",
        "receipt_document_ids": ["receipt"],
        "rows": rows})
    assert saved.status_code == 200, saved.get_json()

    inbox = client.get("/api/documents/inbox").get_json()["data"]["documents"]
    assert inbox == []
    assert client.get("/api/nav-counts").get_json()["data"]["inbox"] == 0
    detail = client.get(
        f"/api/review/item/direct_expense/{vid}").get_json()["data"]
    assert {doc["document_id"] for doc in detail["documents"]} == {
        "voucher", "receipt"}

    saved = post(client, csrf, url, {
        "submission_id": sid(), "expected_version": 2,
        "primary_document_id": "voucher",
        "receipt_document_ids": [],
        "rows": rows})
    assert saved.status_code == 200, saved.get_json()
    inbox = client.get("/api/documents/inbox").get_json()["data"]["documents"]
    assert [doc["document_id"] for doc in inbox] == ["receipt"]
    assert client.get("/api/nav-counts").get_json()["data"]["inbox"] == 1

    saved = post(client, csrf, url, {
        "submission_id": sid(), "expected_version": 3,
        "primary_document_id": None,
        "receipt_document_ids": [],
        "rows": rows})
    assert saved.status_code == 200, saved.get_json()
    inbox = client.get("/api/documents/inbox").get_json()["data"]["documents"]
    assert {doc["document_id"] for doc in inbox} == {"voucher", "receipt"}
    assert client.get("/api/nav-counts").get_json()["data"]["inbox"] == 2
    detail = client.get(
        f"/api/review/item/direct_expense/{vid}").get_json()["data"]
    assert detail["documents"] == []


def test_hidden_staged_documents_still_complete_the_direct_expense(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    document(conn, "voucher")
    document(conn, "receipt")
    rows = [{"purpose": "Labor", "usd": "20",
             "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"}]
    saved = post(client, csrf, f"/api/review/direct-expense/{vid}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "primary_document_id": "voucher",
        "receipt_document_ids": ["receipt"], "rows": rows})
    assert saved.status_code == 200, saved.get_json()
    assert client.get("/api/documents/inbox").get_json()["data"]["documents"] == []
    completed = post(client, csrf,
                     f"/api/review/direct-expense/{vid}/complete", {
                         "submission_id": sid(), "expected_version": 2,
                         "voucher_document_id": "voucher",
                         "receipt_document_ids": ["receipt"], "rows": rows})
    assert completed.status_code == 200, completed.get_json()
    assert client.get("/api/documents/inbox").get_json()["data"]["documents"] == []


def test_inbox_confirmation_cannot_displace_a_saved_voucher(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    url = f"/api/review/direct-expense/{vid}"
    saved = post(client, csrf, f"{url}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "primary_document_id": document(conn, "saved"), "receipt_document_ids": []})
    assert saved.status_code == 200
    targets = client.get("/api/review/worklist").json["data"]["attachment_targets"]
    assert next(t for t in targets if t["id"] == vid)["needs"] == ["codes"]
    # The QR confirmation button in another tab fetches a fresh version.
    response = post(client, csrf, f"{url}/attach-voucher", {
        "submission_id": sid(), "expected_version": saved.json["data"]["version"],
        "document_id": document(conn, "other")})
    assert response.json["error"]["code"] == "voucher_staged"
    detail = client.get(f"/api/review/item/direct_expense/{vid}").json["data"]
    assert detail["review_draft"]["primary_document_id"] == "saved"
    assert not detail["voucher"]["purpose_locked"]
    assert [d["document_id"] for d in client.get("/api/documents/inbox").json["data"]["documents"]] == ["other"]


def test_receipt_autosave_does_not_change_the_payment_or_saved_coding(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    url = f"/api/review/direct-expense/{vid}/draft"
    def save(version, **values):
        return post(client, csrf, url, dict(submission_id=sid(), expected_version=version, **values))

    row = {"purpose": "Supplies", "usd": "20", "project": "School"}
    assert save(1, rows=[row], voucher_notes="Approved", primary_document_id=document(conn, "signed"),
                use_voucher_as_receipt=True).status_code == 200
    before = tuple(conn.execute("SELECT * FROM transactions WHERE voucher_id=?", (vid,)).fetchone())
    assert save(2, rows=[dict(row, usd="24")]).json["error"]["code"] == "amount_changed"
    assert save(2, receipt_document_ids=[document(conn, "scan")]).status_code == 200
    detail = client.get(f"/api/review/item/direct_expense/{vid}").json["data"]
    assert detail["review_draft"]["rows"][0]["project"] == "School"
    assert detail["review_draft"]["voucher_notes"] == "Approved"
    assert detail["review_draft"]["primary_document_id"] == "signed"
    assert detail["review_draft"]["use_voucher_as_receipt"] is True
    assert detail["review_draft"]["receipt_document_ids"] == ["scan"]
    assert detail["voucher"]["authorized_usd"] == "20.00"
    assert tuple(conn.execute("SELECT * FROM transactions WHERE voucher_id=?", (vid,)).fetchone()) == before
    other = new_signout(conn, purpose="Travel", usd_cents=10_00, seq_no=1)["voucher_id"]
    from cash.web import qr_capture
    qr_capture.record_match(conn, "scan", {"status": "detected", "ids": [other]})
    report = client.get(f"/{other}/api/report").json["data"]
    assert not report["cash_rows"]["voucher_candidate"] and not report["paperwork"]["documents"]
    attach = post(client, csrf, f"/api/review/signout/{other}/attach-voucher", {
        "submission_id": sid(), "expected_version": 1, "document_id": "scan"})
    assert attach.json["error"]["code"] == "document_unavailable"
    attempt = post(client, csrf, f"/{other}/api/rows", {
        "submission_id": sid(), "document_id": "scan"})
    assert attempt.json["error"]["code"] == "document_unavailable"
    assert save(3, receipt_document_ids=[]).status_code == 200
    candidate = client.get(f"/{other}/api/report").json["data"]["cash_rows"]["voucher_candidate"]
    assert candidate["document_id"] == "scan"
    assert post(client, csrf, f"/{other}/api/rows", {
        "submission_id": sid(), "document_id": "scan"}).status_code == 200


def test_direct_expense_description_updates_the_printed_voucher(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    detail = client.get(
        f"/api/review/item/direct_expense/{vid}").get_json()["data"]
    assert detail["voucher"]["purpose"] == "Supplies"
    assert detail["voucher"]["purpose_locked"] is False
    saved = post(client, csrf, f"/api/review/direct-expense/{vid}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "rows": [{"purpose": "Changed description", "usd": "20"}]})
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["data"]["purpose"] == "Changed description"
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == (
        "Changed description")
    detail = client.get(
        f"/api/review/item/direct_expense/{vid}").get_json()["data"]
    assert detail["voucher"]["purpose"] == "Changed description"
    assert detail["voucher"]["purpose_locked"] is False


def test_direct_expense_purpose_locks_when_the_signed_voucher_is_filed(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    document(conn, "signed")
    attached = post(client, csrf,
                    f"/api/review/direct-expense/{vid}/attach-voucher", {
                        "submission_id": sid(), "expected_version": 1,
                        "document_id": "signed"})
    assert attached.status_code == 200, attached.get_json()
    detail = client.get(
        f"/api/review/item/direct_expense/{vid}").get_json()["data"]
    assert detail["voucher"]["purpose_locked"] is True
    locked = post(client, csrf, f"/api/review/direct-expense/{vid}/draft", {
        "submission_id": sid(), "expected_version": 2,
        "rows": [{"purpose": "Too late", "usd": "20"}]})
    assert locked.status_code == 422, locked.get_json()
    assert locked.get_json()["error"]["code"] == "voucher_filed"
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == "Supplies"


def test_direct_expense_notes_remain_editable_after_voucher_filing(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    txn_id = pending_expense_review["txn_ids"][0]
    document(conn, "signed")
    attached = post(client, csrf,
                    f"/api/review/direct-expense/{vid}/attach-voucher", {
                        "submission_id": sid(), "expected_version": 1,
                        "document_id": "signed"})
    assert attached.status_code == 200, attached.get_json()
    edits_before = conn.execute(
        "SELECT COUNT(*) FROM transaction_edits WHERE txn_id=?", (txn_id,)).fetchone()[0]
    rows = [{"purpose": "Supplies", "usd": "20",
             "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"}]
    saved = post(client, csrf, f"/api/review/direct-expense/{vid}/draft", {
        "submission_id": sid(), "expected_version": 2,
        "primary_document_id": "signed", "voucher_notes": "Draft bookkeeper note",
        "rows": rows})
    assert saved.status_code == 200, saved.get_json()
    assert conn.execute("SELECT notes FROM vouchers WHERE voucher_id=?",
                        (vid,)).fetchone()[0] == "Draft bookkeeper note"
    assert conn.execute("SELECT notes FROM transactions WHERE txn_id=?",
                        (txn_id,)).fetchone()[0] == "Draft bookkeeper note"
    assert conn.execute(
        "SELECT COUNT(*) FROM transaction_edits WHERE txn_id=?", (txn_id,)).fetchone()[0] == edits_before

    completed = post(client, csrf, f"/api/review/direct-expense/{vid}/complete", {
        "submission_id": sid(), "expected_version": saved.get_json()["data"]["version"],
        "voucher_document_id": "signed", "voucher_notes": "Final bookkeeper note",
        "rows": rows})
    assert completed.status_code == 200, completed.get_json()
    assert conn.execute("SELECT notes FROM vouchers WHERE voucher_id=?",
                        (vid,)).fetchone()[0] == "Final bookkeeper note"
    assert conn.execute("SELECT notes FROM transactions WHERE txn_id=?",
                        (txn_id,)).fetchone()[0] == "Final bookkeeper note"
    assert conn.execute(
        "SELECT COUNT(*) FROM transaction_edits WHERE txn_id=?", (txn_id,)).fetchone()[0] == edits_before


def test_completing_a_direct_expense_keeps_its_last_description(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    document(conn, "signed")
    completed = post(client, csrf,
                     f"/api/review/direct-expense/{vid}/complete", {
                         "submission_id": sid(), "expected_version": 1,
                         "voucher_document_id": "signed",
                         "rows": [{"purpose": "Completed description",
                                   "usd": "20",
                                   "expense_account": "EXP_SUPPLIES",
                                   "class_code": "GENERAL"}]})
    assert completed.status_code == 200, completed.get_json()
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == (
        "Completed description")


def test_signout_purpose_is_mutable_until_the_signed_voucher_is_filed(
        conn, client, csrf):
    opening(conn)
    vid = new_signout(conn, purpose="Old purpose", usd_cents=100_00)["voucher_id"]
    detail = client.get(f"/api/review/item/signout/{vid}").get_json()["data"]
    assert detail["voucher"]["purpose_locked"] is False
    updated = client.patch(
        f"/api/vouchers/{vid}/purpose",
        json={"submission_id": sid(), "expected_version": 1,
              "purpose": "New purpose"},
        headers={"X-CSRF": csrf})
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["data"]["purpose"] == "New purpose"
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == (
        "New purpose")
    document(conn, "signed")
    attached = post(client, csrf, f"/api/review/signout/{vid}/attach-voucher", {
        "submission_id": sid(), "expected_version": 2,
        "document_id": "signed"})
    assert attached.status_code == 200, attached.get_json()
    detail = client.get(f"/api/review/item/signout/{vid}").get_json()["data"]
    assert detail["voucher"]["purpose_locked"] is True
    locked = client.patch(
        f"/api/vouchers/{vid}/purpose",
        json={"submission_id": sid(), "expected_version": 3,
              "purpose": "Too late"},
        headers={"X-CSRF": csrf})
    assert locked.status_code == 422, locked.get_json()
    assert locked.get_json()["error"]["code"] == "voucher_filed"
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == (
        "New purpose")


def test_direct_expense_drafts_with_a_row_per_receipt_become_one_payment():
    from cash.prep import load_direct_expense_review
    part = {"receipt_total": None, "class_code": "GENERAL", "splits": []}
    draft = load_direct_expense_review(json.dumps({
        "format": 2, "primary_document_id": "voucher",
        "use_voucher_as_receipt": False, "rows": [
            {**part, "document_id": "one", "date": "2026-08-02", "vendor": "A",
             "purpose": "First", "project": "ALPHA", "usd": 10_00, "mxn": 0,
             "expense_account": "EXP_SUPPLIES"},
            {**part, "document_id": "two", "date": "2026-08-03", "vendor": "B",
             "purpose": "Second", "project": "", "usd": 5_00, "mxn": 0,
             "expense_account": "EXP_PROGRAMS"}]}))
    assert draft["receipt_document_ids"] == ["one", "two"]
    assert draft["primary_document_id"] == "voucher"
    [row] = draft["rows"]
    assert (row["purpose"], row["project"], row["usd"], row["mxn"]) == (
        "First", "ALPHA", 15_00, 0)
    assert [(split["purpose"], split["usd"], split["expense_account"])
            for split in row["splits"]] == [
        ("First", 10_00, "EXP_SUPPLIES"), ("Second", 5_00, "EXP_PROGRAMS")]

    single = load_direct_expense_review(json.dumps({
        "format": 2, "primary_document_id": None, "use_voucher_as_receipt": True,
        "rows": [{**part, "document_id": None, "date": "2026-08-02", "vendor": "A",
                  "purpose": "Only", "project": "", "usd": 10_00, "mxn": 0,
                  "expense_account": "EXP_SUPPLIES"}]}))
    assert single["receipt_document_ids"] == []
    assert single["rows"] == [{**part, "purpose": "Only", "project": "",
                               "usd": 10_00, "mxn": 0,
                               "expense_account": "EXP_SUPPLIES"}]


def test_signout_and_addendum_paperwork_are_typed_review_commands(
        conn, client, csrf):
    opening(conn)
    signout = new_signout(conn, purpose="School supplies",
                          usd_cents=100_00, mxn_centavos=200_00)["voucher_id"]
    addendum = run_command(
        conn, sid(), "prepare_addendum",
        lambda c: prepare_addendum(
            c, submission_id=sid(), voucher_id=signout,
            date="2026-08-03", seq_no=0, kind="positive", reason="More",
            usd_cents=10_00))["addendum_id"]
    document(conn, "signout-paper")
    document(conn, "addendum-paper")

    signout_tokens = printed_tokens(client.get(f"/voucher/{signout}/print"))
    assert signout_tokens["SIGNOUT_RECIPIENT"] == "Ana"
    assert signout_tokens["VENDOR"] == ""
    addendum_tokens = printed_tokens(client.get(
        f"/voucher/{signout}/addendum/{addendum}/print"))
    assert addendum_tokens["REASON"] == "More"

    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert {(item["kind"], item["id"]) for item in work} >= {
        ("signout", signout), ("addendum", addendum)}
    signout_item = next(item for item in work if item["kind"] == "signout")
    assert signout_item["date"] == "2026-08-02"
    ledger = client.get("/api/ledger").get_json()["data"]
    signout_row = next(
        row for row in ledger["transactions"]
        if row["voucher_id"] == signout and row["txn_type"] == "signout")
    addendum_row = next(
        row for row in ledger["transactions"]
        if row["addendum_id"] == addendum)
    assert signout_row["incomplete"] is True
    assert addendum_row["incomplete"] is True
    open_signouts = {s["voucher_id"] for s in client.get(
        "/api/balances").get_json()["data"]["signouts"] if s["open"]}
    assert signout in open_signouts
    response = post(client, csrf, f"/api/review/signout/{signout}/attach-voucher", {
        "submission_id": sid(), "expected_version": 1,
        "document_id": "signout-paper"})
    assert response.status_code == 200
    assert conn.execute("SELECT status FROM vouchers WHERE voucher_id=?",
                        (signout,)).fetchone()[0] == "pending"
    response = post(client, csrf, f"/api/review/addendum/{addendum}/complete", {
        "submission_id": sid(), "expected_version": 1,
        "document_id": "addendum-paper"})
    assert response.status_code == 200
    assert conn.execute("SELECT status FROM addenda WHERE addendum_id=?",
                        (addendum,)).fetchone()[0] == "complete"
    ledger = client.get("/api/ledger").get_json()["data"]
    signout_row = next(
        row for row in ledger["transactions"]
        if row["voucher_id"] == signout and row["txn_type"] == "signout")
    addendum_row = next(
        row for row in ledger["transactions"]
        if row["addendum_id"] == addendum)
    assert signout_row["incomplete"] is False
    assert addendum_row["incomplete"] is False
    open_signouts = {s["voucher_id"] for s in client.get(
        "/api/balances").get_json()["data"]["signouts"] if s["open"]}
    assert signout in open_signouts
    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert ("signout", signout) not in {(item["kind"], item["id"]) for item in work}
    assert ("addendum", addendum) not in {(item["kind"], item["id"]) for item in work}


def test_voided_signout_disappears_from_review_worklist(conn, client, csrf):
    opening(conn)
    mistaken = prepare_signout(
        conn, submission_id=sid(), date="2026-08-02", seq_no=0,
        recipient="Ana", purpose="Supplies", notes="",
        mxn_centavos=100_00)
    replacement = prepare_signout(
        conn, submission_id=sid(), date="2026-08-02", seq_no=1,
        recipient="Ana", purpose="Supplies", notes="",
        mxn_centavos=150_00)
    txn_id = mistaken["txn_ids"][0]
    before = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert {item["id"] for item in before if item["kind"] == "signout"} == {
        mistaken["voucher_id"], replacement["voucher_id"]}
    assert client.get("/api/balances").get_json()["data"]["safe"]["mxn"] == "1300.00"

    response = post(client, csrf, f"/api/ledger/{txn_id}/void", {
        "submission_id": sid(), "expected_version": 1,
        "reason": "Incorrect amount"})
    assert response.status_code == 200, response.get_json()
    after = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert {item["id"] for item in after if item["kind"] == "signout"} == {
        replacement["voucher_id"]}
    balances = client.get("/api/balances").get_json()["data"]
    assert [item["voucher_id"] for item in balances["signouts"]] == [
        replacement["voucher_id"]]
    assert balances["totals"]["open_count"] == 1
    assert balances["safe"]["mxn"] == "1400.00"
    assert balances["totals"]["tracked_mxn"] == "1550.00"
    assert tuple(conn.execute("SELECT status, void_reason FROM vouchers WHERE voucher_id=?",
                        (mistaken["voucher_id"],)).fetchone()) == ("void", "Incorrect amount")


def test_voiding_a_direct_expense_voids_the_payment_and_voucher(conn, client, csrf):
    opening(conn)
    conn.execute("INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    pending = prepare_direct_expense(
        conn, submission_id=sid(), date="2026-08-02", seq_no=0,
        recipient="Vendor", purpose="Unfinished", notes="", usd_cents=10_00)
    document(conn, "early")
    early = post(client, csrf, f"/api/ledger/{pending['txn_ids'][0]}/receipts",
                 {"submission_id": sid(), "document_id": "early"})
    assert early.get_json()["error"]["code"] == "not_complete"
    assert post(client, csrf, f"/api/review/direct-expense/{pending['voucher_id']}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "rows": [{"usd": "10"}]}).status_code == 200
    response = post(client, csrf, f"/api/ledger/{pending['txn_ids'][0]}/void", {
        "submission_id": sid(), "expected_version": 1, "reason": "Never paid"})
    assert response.status_code == 200, response.get_json()
    assert conn.execute("SELECT status FROM vouchers WHERE voucher_id=?",
                        (pending["voucher_id"],)).fetchone()[0] == "void"
    assert conn.execute("SELECT COUNT(*) FROM direct_expense_review_drafts").fetchone()[0] == 0

    done = prepare_direct_expense(
        conn, submission_id=sid(), date="2026-08-03", seq_no=0,
        recipient="Vendor", purpose="Split", notes="", usd_cents=30_00)
    for name in ("voucher", "receipt"):
        document(conn, name)
    assert post(client, csrf, f"/api/review/direct-expense/{done['voucher_id']}/complete", {
        "submission_id": sid(), "expected_version": 1, "voucher_document_id": "voucher",
        "receipt_document_ids": ["receipt"], "rows": [{"usd": "30", "splits": [
            {"usd": "20", "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"},
            {"usd": "10", "expense_account": "EXP_PROGRAMS", "class_code": "GENERAL"}]}],
    }).status_code == 200
    lines = [row[0] for row in conn.execute(
        "SELECT txn_id FROM transactions WHERE voucher_id=? ORDER BY txn_id",
        (done["voucher_id"],))]
    second = client.get(f"/api/ledger/{lines[1]}").get_json()["data"]["transaction"]
    response = post(client, csrf, f"/api/ledger/{lines[1]}/void", {
        "submission_id": sid(), "expected_version": second["version"],
        "reason": "Duplicate"})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["voided_txn_ids"] == lines
    assert {row[0] for row in conn.execute(
        "SELECT posting_state FROM transactions WHERE voucher_id=?",
        (done["voucher_id"],))} == {"void"}
    assert conn.execute("SELECT status FROM vouchers WHERE voucher_id=?",
                        (done["voucher_id"],)).fetchone()[0] == "void"
    assert conn.execute("SELECT status FROM receipts WHERE voucher_id=?",
                        (done["voucher_id"],)).fetchone()[0] == "void"
    assert conn.execute("SELECT COUNT(*) FROM transaction_edits WHERE txn_id IN (?,?)",
                        lines).fetchone()[0] == 2
    assert client.get("/api/balances").get_json()["data"]["safe"]["usd"] == "1000.00"


def test_signout_closes_when_the_approved_reports_return_addendum_is_filed(
        conn, client, csrf):
    opening(conn)
    signout = new_signout(conn, seq_no=None, purpose="Field work", usd_cents=100_00)["voucher_id"]
    document(conn, "voucher-paper")
    assert post(client, csrf, f"/api/review/signout/{signout}/attach-voucher", {
        "submission_id": sid(), "expected_version": 1,
        "document_id": "voucher-paper"}).status_code == 200
    assert post(client, csrf, f"/{signout}/api/rows", {
        "submission_id": sid(), "kind": "cash_return", "usd": "100"}).status_code == 200
    response = post(client, csrf, f"/{signout}/api/report/approve", {
        "submission_id": sid(), "date": "2026-08-03", "confirmed": True,
        "return_usd": "100"})
    assert response.status_code == 200, response.get_json()
    [addendum] = [row["addendum_id"] for row in response.get_json()["data"]["paperwork"]["addenda"]]
    open_signouts = {s["voucher_id"] for s in client.get(
        "/api/balances").get_json()["data"]["signouts"] if s["open"]}
    assert signout in open_signouts
    state = client.get(f"/{signout}/api/report").get_json()["data"]["paperwork"]
    assert state["reasons"] == ["addendum needed"]
    document(conn, "return-paper")
    assert post(client, csrf, f"/api/review/addendum/{addendum}/complete", {
        "submission_id": sid(), "expected_version": 1,
        "document_id": "return-paper"}).status_code == 200
    open_signouts = {s["voucher_id"] for s in client.get(
        "/api/balances").get_json()["data"]["signouts"] if s["open"]}
    assert signout not in open_signouts
    workspace = client.get(f"/{signout}/api/report").get_json()["data"]
    assert workspace["voucher"]["status"] == "closed"
    assert workspace["paperwork"]["reasons"] == []


def test_signout_filing_files_only_the_voucher(conn, client, csrf):
    opening(conn)
    signout = new_signout(conn, purpose="School supplies",
                          usd_cents=100_00, mxn_centavos=200_00)["voucher_id"]
    document(conn, "signed-signout")
    document(conn, "vendor-receipt")

    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    item = next(row for row in work if row["kind"] == "signout")
    assert item["badges"] == ["Needs voucher"]

    for field, value in (("use_as_receipt", True),
                         ("receipt_document_id", "vendor-receipt")):
        response = post(client, csrf, f"/api/review/signout/{signout}/attach-voucher", {
            "submission_id": sid(), "expected_version": 1,
            "document_id": "signed-signout", field: value})
        assert response.status_code == 422, response.get_json()
        assert response.get_json()["error"]["code"] == "unknown_fields"

    response = post(client, csrf, f"/api/review/signout/{signout}/attach-voucher", {
        "submission_id": sid(), "expected_version": 1,
        "document_id": "signed-signout"})
    assert response.status_code == 200, response.get_json()

    documents = [tuple(row) for row in conn.execute(
        "SELECT td.document_id, td.role FROM transaction_documents td"
        " JOIN transactions t ON t.txn_id=td.txn_id"
        " WHERE t.voucher_id=? AND t.txn_type='signout'", (signout,))]
    assert documents == [("signed-signout", "voucher")]
    assert conn.execute(
        "SELECT state FROM documents WHERE document_id='vendor-receipt'"
    ).fetchone()[0] == "inbox"


def test_direct_expense_payment_is_split_by_code_in_place(
        conn, client, csrf):
    opening(conn)
    conn.execute(
        "INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    prepared = run_command(
        conn, sid(), "prepare_direct",
        lambda c: prepare_direct_expense(
            c, submission_id=sid(), date="2026-08-02", seq_no=0,
            recipient="Vendor", purpose="Supplies", notes="",
            usd_cents=50_00, mxn_centavos=0))
    voucher_id = prepared["voucher_id"]
    voucher = conn.execute("SELECT * FROM vouchers WHERE voucher_id=?",
                           (voucher_id,)).fetchone()
    assert voucher["authorized_usd_cents"] == 50_00
    before_safe = repo.replay_projected(conn).states["SAFE"].usd
    document(conn, "signed-voucher")
    response = post(
        client, csrf, f"/api/review/direct-expense/{voucher_id}/complete", {
            "submission_id": sid(), "expected_version": 1,
            "voucher_document_id": "signed-voucher",
            "rows": [{"usd": "50.00", "project": "OFFICE", "splits": [
                {"expense_account": "EXP_SUPPLIES", "usd": "30.00",
                 "class_code": "GENERAL", "purpose": "Paper"},
                {"expense_account": "EXP_PROGRAMS", "usd": "20.00",
                 "class_code": "GENERAL", "purpose": "Markers"},
            ]}]})
    assert response.status_code == 200, response.get_json()
    rows = conn.execute(
        "SELECT txn_id, movement_id, posting_state, usd_cents, receipt_face_usd_cents,"
        " project, description FROM transactions WHERE voucher_id=?"
        " ORDER BY allocation_line", (voucher_id,)).fetchall()
    assert rows[0]["txn_id"] == prepared["txn_ids"][0]
    assert {row["movement_id"] for row in rows} == {prepared["movement_id"]}
    assert {row["posting_state"] for row in rows} == {"active"}
    assert [row["usd_cents"] for row in rows] == [30_00, 20_00]
    assert [row["receipt_face_usd_cents"] for row in rows] == [None, None]
    assert [row["project"] for row in rows] == ["OFFICE", "OFFICE"]
    assert [row["description"] for row in rows] == ["Paper", "Markers"]
    # Coding splits the payment in place; cash moved exactly once.
    assert repo.replay_projected(conn).states["SAFE"].usd == before_safe
    work = client.get("/api/review/worklist").json["data"]
    [item] = work["items"]
    assert item["kind"] == "late_receipt" and item["needs"] == ["receipt"]
    assert item["usd"] == "50.00" and item["url"] == f"/ledger?txn={rows[0]['txn_id']}"
    assert work["attachment_targets"] == [item]
    assert post(client, csrf, f"/api/ledger/{item['txn_id']}/receipts", {
        "submission_id": sid(), "document_id": document(conn, "late")}).status_code == 200
    assert client.get("/api/review/worklist").json["data"]["items"] == []


def test_direct_expense_may_add_change_received_but_not_change_the_payment(
        conn, client, csrf):
    opening(conn)
    conn.execute(
        "INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    prepared = run_command(
        conn, sid(), "prepare_direct",
        lambda c: prepare_direct_expense(
            c, submission_id=sid(), date="2026-08-02", seq_no=0,
            recipient="Vendor", purpose="Tires", notes="", usd_cents=100_00))
    voucher_id = prepared["voucher_id"]
    document(conn, "signed-voucher")
    url = f"/api/review/direct-expense/{voucher_id}/complete"
    body = {"submission_id": sid(), "expected_version": 1,
            "voucher_document_id": "signed-voucher",
            "rows": [{"usd": "90.00", "expense_account": "EXP_SUPPLIES",
                      "class_code": "GENERAL"}]}
    spent_less = post(client, csrf, url, body)
    assert spent_less.status_code == 422
    assert spent_less.get_json()["error"]["code"] == "amount_changed"
    body["rows"][0].update(usd="100.00", mxn="-100.00", receipt_total="1500.00")
    response = post(client, csrf, url, {**body, "submission_id": sid()})
    assert response.status_code == 200, response.get_json()
    row = conn.execute(
        "SELECT txn_id, usd_cents, mxn_centavos, receipt_face_mxn_centavos"
        " FROM transactions WHERE voucher_id=?", (voucher_id,)).fetchone()
    assert tuple(row) == (prepared["txn_ids"][0], 100_00, -100_00, 1500_00)


def test_submitted_expense_reports_are_listed_with_a_link_to_their_page(
        conn, client, csrf):
    opening(conn)
    voucher_id = new_signout(conn, purpose="Program", mxn_centavos=500_00)["voucher_id"]
    listed = lambda: [item for item in client.get("/api/review/worklist").get_json()
                      ["data"]["items"] if item["kind"] == "expense_report"]
    response = post(client, csrf, f"/{voucher_id}/api/rows", {
        "submission_id": sid(), "date": "2026-08-03", "purpose": "Materials",
        "mxn": "100", "no_receipt_reason": "Market stall"})
    assert response.status_code == 200, response.get_json()
    assert post(client, csrf, f"/{voucher_id}/api/rows", {
        "submission_id": sid(), "kind": "cash_return", "mxn": "400"}).status_code == 200
    assert listed() == []
    response = post(client, csrf, f"/{voucher_id}/api/report/submit", {"submission_id": sid()})
    assert response.status_code == 200, response.get_json()
    [item] = listed()
    assert (item["id"], item["label"], item["url"], item["receipt"]) == (
        voucher_id, "Ana", f"/{voucher_id}", "2 rows")


@pytest.fixture
def pending_expense_review(conn, client, csrf):
    opening(conn)
    conn.execute("INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense", "date": "2026-08-02",
        "recipient": "Vendor", "purpose": "Supplies", "usd": "20",
    }).get_json()["data"]
    return prepared


@pytest.mark.parametrize("as_receipt", [False, True])
def test_direct_voucher_attaches_before_coding_and_survives_split_completion(
        conn, client, csrf, pending_expense_review, as_receipt):
    vid = pending_expense_review["voucher_id"]
    document(conn, "signed")
    before = [tuple(row) for row in conn.execute("SELECT * FROM transactions")]
    revision = repo.ledger_revision(conn)
    body = {"submission_id": sid(), "expected_version": 1, "document_id": "signed",
            "use_voucher_as_receipt": as_receipt}
    url = f"/api/review/direct-expense/{vid}/attach-voucher"
    attached = post(client, csrf, url, body)
    assert attached.status_code == 200, attached.get_json()
    assert post(client, csrf, url, body).get_json() == attached.get_json()
    assert [tuple(row) for row in conn.execute("SELECT * FROM transactions")] == before
    assert repo.ledger_revision(conn) == revision
    assert conn.execute("SELECT status FROM vouchers WHERE voucher_id=?", (vid,)).fetchone()[0] == "pending"
    assert conn.execute("SELECT state FROM documents WHERE document_id='signed'").fetchone()[0] == "filed"
    assert conn.execute("SELECT count(*) FROM transaction_documents WHERE document_id='signed'").fetchone()[0] == (2 if as_receipt else 1)
    work = client.get("/api/review/worklist").get_json()["data"]["items"]
    assert next(item for item in work if item["id"] == vid)["badges"] == ["Needs codes"]
    draft = {"submission_id": sid(), "expected_version": 2,
             "primary_document_id": "signed", "rows": [{"usd": "20"}]}
    saved = post(client, csrf, f"/api/review/direct-expense/{vid}/draft", draft)
    assert saved.status_code == 200, saved.get_json()
    completed = post(client, csrf, f"/api/review/direct-expense/{vid}/complete", {
        "submission_id": sid(), "expected_version": 3, "voucher_document_id": "signed",
        "use_voucher_as_receipt": False,
        "rows": [{"usd": "20", "splits": [
            {"usd": "12", "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"},
            {"usd": "8", "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"}]}]})
    assert completed.status_code == 200, completed.get_json()
    links = conn.execute("SELECT txn_id, role FROM transaction_documents WHERE document_id='signed'").fetchall()
    assert len(links) == (4 if as_receipt else 2)
    assert {row["txn_id"] for row in links} == set(completed.get_json()["data"]["txn_ids"])

    txn_ids = completed.get_json()["data"]["txn_ids"]
    attention_url = f"/api/ledger?voucher={vid}&view=attention"
    attention = client.get(attention_url).get_json()["data"]["transactions"]
    assert {row["txn_id"] for row in attention} == (set() if as_receipt else set(txn_ids))
    for txn_id in txn_ids:
        row = client.get(f"/api/ledger/{txn_id}").get_json()["data"]["transaction"]
        assert row["incomplete"] == row["missing_receipt"] == (not as_receipt)
    if not as_receipt:
        document(conn, "late")
        assert post(client, csrf, f"/api/ledger/{txn_ids[0]}/receipts", {
            "submission_id": sid(), "document_id": "late"}).status_code == 200
        assert client.get(attention_url).get_json()["data"]["transactions"] == []


def test_only_an_admin_can_mark_the_current_filed_direct_voucher_as_a_receipt(
        app, conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    url = f"/api/vouchers/{vid}/use-as-receipt"
    signed = document(conn, "signed")
    body = {"submission_id": sid(), "document_id": signed, "expected_version": 1}
    assert post(client, csrf, url, body).status_code == 422
    assert post(client, csrf, f"/api/review/direct-expense/{vid}/attach-voucher", {
        **body, "submission_id": sid()}).status_code == 200
    assert post(client, csrf, url, body).status_code == 409
    body["expected_version"] = 2
    user = app.test_client()
    token = user.post("/api/user-login", json={"password": "x"}).json["data"]["csrf"]
    assert post(user, token, url, body).status_code == 401
    assert client.post(url, json=body).status_code == 403

    signout = new_signout(conn, purpose="Travel", usd_cents=1000, seq_no=None)["voucher_id"]
    other = document(conn, "custody")
    assert post(client, csrf, f"/api/review/signout/{signout}/attach-voucher", {
        "submission_id": sid(), "expected_version": 1, "document_id": other}).status_code == 200
    for target in (vid, signout):
        assert post(client, csrf, f"/api/vouchers/{target}/use-as-receipt",
                    {**body, "document_id": other}).status_code == 422
    assert not conn.execute("SELECT 1 FROM transaction_documents WHERE role='support'").fetchone()

    saved = post(client, csrf, url, body)
    assert saved.status_code == 200, saved.json
    assert saved.json["data"]["version"] == 3
    detail = client.get(f"/api/review/item/direct_expense/{vid}").json["data"]
    assert detail["voucher"]["status"] == "pending"
    assert set(detail["documents"][0]["roles"]) == {"voucher", "support"}
    # A new request cannot add duplicate links or advance the version again.
    again = post(client, csrf, url, {**body, "submission_id": sid(), "expected_version": 3})
    assert again.json == saved.json
    completed = post(client, csrf, f"/api/review/direct-expense/{vid}/complete", {
        "submission_id": sid(), "expected_version": 3, "voucher_document_id": signed,
        "rows": [{"usd": "20", "expense_account": "EXP_SUPPLIES", "class_code": "GENERAL"}]})
    assert completed.status_code == 200, completed.json
    assert not repo.missing_direct_receipts(conn)


def test_direct_voucher_attachment_rejects_stale_missing_and_replacement(
        conn, client, csrf, pending_expense_review):
    vid = pending_expense_review["voucher_id"]
    document(conn, "signed")
    document(conn, "other")
    url = f"/api/review/direct-expense/{vid}/attach-voucher"
    for version, did in [(2, "signed"), (1, "missing")]:
        result = post(client, csrf, url, {
            "submission_id": sid(), "expected_version": version, "document_id": did})
        assert result.status_code in (409, 422)
        assert conn.execute("SELECT count(*) FROM transaction_documents").fetchone()[0] == 0
    assert post(client, csrf, url, {
        "submission_id": sid(), "expected_version": 1, "document_id": "signed"}).status_code == 200
    replacement = post(client, csrf, url, {
        "submission_id": sid(), "expected_version": 2, "document_id": "other"})
    assert replacement.get_json()["error"]["code"] == "voucher_already_filed"
    assert conn.execute("SELECT state FROM documents WHERE document_id='other'").fetchone()[0] == "inbox"


def test_expense_review_progress_persists_without_paperwork(
        conn, client, csrf, pending_expense_review):
    prepared = pending_expense_review
    voucher_id = prepared["voucher_id"]
    url = f"/api/review/direct-expense/{voucher_id}/draft"
    before = client.get(f"/api/ledger/{prepared['txn_ids'][0]}").get_json()["data"]
    body = {"submission_id": sid(), "expected_version": 1, "rows": [{
        "usd": "20", "project": "School", "splits": [
            {"expense_account": "EXP_SUPPLIES", "class_code": "GENERAL", "usd": "12"},
            {"expense_account": "", "class_code": None, "usd": "8"},
        ],
    }]}
    response = post(client, csrf, url, body)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["status"] == "pending"
    assert post(client, csrf, url, body).get_json() == response.get_json()
    detail = client.get(f"/api/review/item/direct_expense/{voucher_id}").get_json()["data"]
    row = detail["review_draft"]["rows"][0]
    assert [(s["expense_account"], s["class_code"], s["usd"])
            for s in row["splits"]] == [("EXP_SUPPLIES", "GENERAL", "12.00"), (None, None, "8.00")]
    assert row["project"] == "School"
    assert detail["voucher"]["status"] == "pending"
    assert detail["voucher"]["version"] == 2
    assert client.get(f"/api/ledger/{prepared['txn_ids'][0]}").get_json()["data"] == before
    assert client.get("/api/review/worklist").get_json()["data"]["items"][0]["id"] == voucher_id
    stale = post(client, csrf, url, {**body, "submission_id": sid()})
    assert stale.status_code == 409
    complete = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/complete", {
        "submission_id": sid(), "expected_version": 2, "rows": body["rows"],
    })
    assert complete.get_json()["error"]["code"] == "voucher_required"


@pytest.mark.parametrize("allocation,error", [
    ({"expense_account": "SAFE"}, "bad_expense_account"),
    ({"expense_account": "UNALLOCATED_EXPENSE"}, "bad_expense_account"),
    ({"expense_account": "EXP_SUPPLIES", "class_code": "UNKNOWN"}, "bad_class"),
])
def test_expense_review_progress_validates_selected_codes(
        client, csrf, pending_expense_review, allocation, error):
    voucher_id = pending_expense_review["voucher_id"]
    result = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "rows": [{"usd": "20", **allocation}],
    })
    assert result.status_code == 422, result.get_json()
    assert result.get_json()["error"]["code"] == error
    detail = client.get(f"/api/review/item/direct_expense/{voucher_id}").get_json()["data"]
    assert detail["review_draft"] is None
    assert detail["voucher"]["version"] == 1


def test_expense_review_progress_does_not_file_documents(
        conn, client, csrf, pending_expense_review):
    voucher_id = pending_expense_review["voucher_id"]
    document(conn, "signed-voucher")
    rows = [{"expense_account": "EXP_SUPPLIES", "class_code": "GENERAL", "usd": "20"}]
    body = {"submission_id": sid(), "expected_version": 1,
            "primary_document_id": "signed-voucher", "use_voucher_as_receipt": True,
            "rows": rows}
    draft_url = f"/api/review/direct-expense/{voucher_id}/draft"
    assert post(client, csrf, draft_url, body).status_code == 200
    assert conn.execute("SELECT state FROM documents WHERE document_id='signed-voucher'").fetchone()[0] == "inbox"
    assert conn.execute("SELECT COUNT(*) FROM transaction_documents").fetchone()[0] == 0
    result = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/complete", {
        "submission_id": sid(), "expected_version": 2,
        "voucher_document_id": "signed-voucher", "rows": rows,
    })
    assert result.status_code == 200, result.get_json()
    assert conn.execute("SELECT COUNT(*) FROM direct_expense_review_drafts").fetchone()[0] == 0
    rejected = post(client, csrf, draft_url, {**body, "submission_id": sid(), "expected_version": 3})
    assert rejected.get_json()["error"]["code"] == "not_pending"


@pytest.fixture
def completed_expense(conn, client, csrf):
    opening(conn)
    conn.execute(
        "INSERT INTO classes (class_code, name) VALUES ('GENERAL','General')")
    conn.execute(
        "INSERT INTO classes (class_code, name, active)"
        " VALUES ('OLD','Old class',0)")
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense", "date": "2026-08-02",
        "recipient": "Vendor", "purpose": "Supplies", "usd": "20",
    }).get_json()["data"]
    voucher_id = prepared["voucher_id"]
    document(conn, "signed-voucher")
    completed = post(
        client, csrf, f"/api/review/direct-expense/{voucher_id}/complete", {
            "submission_id": sid(), "expected_version": 1,
            "voucher_document_id": "signed-voucher", "use_voucher_as_receipt": True,
            "rows": [{"expense_account": "EXP_SUPPLIES", "class_code": "GENERAL",
                      "usd": "20"}],
        })
    assert completed.status_code == 200, completed.get_json()
    txn_id = completed.get_json()["data"]["txn_ids"][0]
    return client.get(f"/api/ledger/{txn_id}").get_json()["data"]


@pytest.mark.parametrize("class_code,error_code", [
    (None, "class_required"), ("", "class_required"),
    ("UNKNOWN", "bad_class"), ("OLD", "bad_class"),
])
def test_completed_expense_history_rejects_missing_or_invalid_class(
        conn, client, csrf, completed_expense, class_code, error_code):
    transaction = completed_expense["transaction"]
    url = f"/api/ledger/{transaction['txn_id']}"
    revision = conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0]
    submission_id = sid()
    result = client.patch(url, json={
        "submission_id": submission_id, "expected_version": transaction["version"],
        "class_code": class_code, "reason": "Correct expense classification",
    }, headers={"X-CSRF": csrf})
    assert result.status_code == 422, result.get_json()
    assert result.get_json()["error"]["code"] == error_code
    assert client.get(url).get_json()["data"] == completed_expense
    assert conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0] == revision
    assert conn.execute("SELECT 1 FROM submissions WHERE submission_id=?",
                        (submission_id,)).fetchone() is None


def test_completed_expense_history_allows_valid_class_corrections(
        conn, client, csrf, completed_expense):
    transaction = completed_expense["transaction"]
    url = f"/api/ledger/{transaction['txn_id']}"
    conn.execute("INSERT INTO classes (class_code, name) VALUES ('7.5','Program')")
    result = client.patch(url, json={
        "submission_id": sid(), "expected_version": transaction["version"],
        "class_code": "7.5", "reason": "Correct expense classification",
    }, headers={"X-CSRF": csrf})
    assert result.status_code == 200, result.get_json()
    detail = client.get(url).get_json()["data"]
    assert detail["transaction"]["class_code"] == "7.5"
    assert detail["transaction"]["incomplete"] is False
    assert detail["documents"] == completed_expense["documents"]
    assert len(detail["edits"]) == 1
    assert detail["edits"][0]["changes"] == [{
        "field": "class_code", "before": transaction["class_code"], "after": "7.5",
    }]
    assert "before_json" not in detail["edits"][0]
    assert "after_json" not in detail["edits"][0]
    # Deactivating an existing historical code must not block unrelated edits.
    conn.execute("UPDATE classes SET active=0 WHERE class_code='7.5'")
    result = client.patch(url, json={
        "submission_id": sid(), "expected_version": detail["transaction"]["version"],
        "notes": "Receipt checked",
    }, headers={"X-CSRF": csrf})
    assert result.status_code == 200, result.get_json()


def test_completed_expense_coding_edit_does_not_require_reason(
        conn, client, csrf, completed_expense):
    transaction = completed_expense["transaction"]
    url = f"/api/ledger/{transaction['txn_id']}"
    result = client.patch(url, json={
        "submission_id": sid(), "expected_version": transaction["version"],
        "class_code": "GENERAL", "to_account": "EXP_PROGRAMS",
    }, headers={"X-CSRF": csrf})
    assert result.status_code == 200, result.get_json()
    detail = client.get(url).get_json()["data"]
    assert detail["transaction"]["class_code"] == "GENERAL"
    assert detail["transaction"]["to_account"] == "EXP_PROGRAMS"
    assert detail["edits"][0]["reason"] == ""


def test_pending_expense_history_does_not_require_class(client, conn, csrf):
    opening(conn)
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "direct_expense", "date": "2026-08-02",
        "recipient": "Vendor", "purpose": "Supplies", "usd": "20",
    }).get_json()["data"]
    url = f"/api/ledger/{prepared['txn_ids'][0]}"
    result = client.patch(url, json={
        "submission_id": sid(), "expected_version": 1,
        "class_code": "", "notes": "Awaiting review",
    }, headers={"X-CSRF": csrf})
    assert result.status_code == 200, result.get_json()
    detail = client.get(url).get_json()["data"]["transaction"]
    assert detail["class_code"] is None
    assert detail["incomplete"] is True


@pytest.mark.parametrize("kind,currency", [("signout", "usd"), ("return", "mxn")])
def test_transfer_history_rejects_negative_amount_without_changes(
        conn, client, csrf, kind, currency):
    opening(conn)
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "signout", "date": "2026-08-02",
        "recipient": "Recipient", "purpose": "Supplies",
        "usd": "100", "mxn": "300",
    }).get_json()["data"]
    if kind != "signout":
        response = post(client, csrf, "/api/addenda/prepare", {
            "submission_id": sid(), "voucher_id": prepared["voucher_id"],
            "date": "2026-08-03", "kind": kind, "reason": "Cash handoff",
            "usd": "10", "mxn": "100",
        })
        assert response.status_code == 200, response.get_json()
        prepared = response.get_json()["data"]
    url = f"/api/ledger/{prepared['txn_ids'][0]}"
    before = client.get(url).get_json()["data"]
    balances = repo.replay_projected(conn).states
    revision = conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0]
    submission_id = sid()
    response = client.patch(url, json={
        "submission_id": submission_id,
        "expected_version": before["transaction"]["version"],
        currency: "-300", "reason": "Correct recorded cash amount",
    }, headers={"X-CSRF": csrf})
    assert response.status_code == 422, response.get_json()
    assert response.get_json()["error"]["code"] == "negative_amount"
    assert client.get(url).get_json()["data"] == before
    assert repo.replay_projected(conn).states == balances
    assert conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0] == revision
    assert conn.execute("SELECT 1 FROM submissions WHERE submission_id=?",
                        (submission_id,)).fetchone() is None

    # A positive correction still moves cash between these same accounts.
    response = client.patch(url, json={
        "submission_id": sid(),
        "expected_version": before["transaction"]["version"],
        currency: "50", "reason": "Correct recorded cash amount",
    }, headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    after = repo.replay_projected(conn).states
    delta = 50_00 - int(Decimal(before["transaction"][currency]) * 100)
    source = before["transaction"]["from_account"]
    destination = before["transaction"]["to_account"]
    assert getattr(after[source], currency) == getattr(balances[source], currency) - delta
    assert getattr(after[destination], currency) == getattr(balances[destination], currency) + delta
    assert sum(s.mxn for s in after.values()) == sum(s.mxn for s in balances.values())
    assert sum(s.value_usd for s in after.values()) == sum(s.value_usd for s in balances.values())


@pytest.mark.parametrize("changes,fields", [
    ({"mxn": "310"}, {"mxn_centavos"}),
    ({"usd": "0"}, {"usd_cents"}),
    ({"usd": "0", "mxn": "0"}, {"usd_cents", "mxn_centavos"}),
])
def test_exchange_history_rejects_invalid_signs_and_allows_valid_correction(
        conn, client, csrf, changes, fields):
    opening(conn)
    response = post(client, csrf, "/api/entries/exchange", {
        "submission_id": sid(), "date": "2026-08-02",
        "source_account": "SAFE", "usd": "17", "mxn": "310",
    })
    assert response.status_code == 200, response.get_json()
    txn_id = response.get_json()["data"]["txn_ids"][0]
    url = f"/api/ledger/{txn_id}"
    before = client.get(url).get_json()["data"]
    balances = repo.replay_projected(conn).states
    revision = conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0]
    submission_id = sid()
    response = client.patch(url, json={
        "submission_id": submission_id, "expected_version": 1,
        "reason": "Correct exchange amount", **changes,
    }, headers={"X-CSRF": csrf})
    assert response.status_code == 422, response.get_json()
    assert response.get_json()["error"]["code"] == "bad_exchange"
    assert set(response.get_json()["error"]["fields"]) == fields
    assert client.get(url).get_json()["data"] == before
    assert repo.replay_projected(conn).states == balances
    assert conn.execute("SELECT ledger_revision FROM ledger_state").fetchone()[0] == revision
    assert conn.execute("SELECT 1 FROM submissions WHERE submission_id=?",
                        (submission_id,)).fetchone() is None

    response = client.patch(url, json={
        "submission_id": sid(), "expected_version": 1,
        "usd": "20", "mxn": "-400", "reason": "Correct exchange amount",
    }, headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    result = repo.replay_projected(conn)
    assert result.states["SAFE"].usd == 980_00
    assert result.states["SAFE"].mxn == 1950_00
    assert result.states["SAFE"].basis == 120
    assert result.external_in == sum(s.value_usd for s in result.states.values())


@pytest.mark.parametrize("invalid_existing", [False, True])
def test_startup_reports_all_invalid_active_signs_without_changing_history(
        conn, client, csrf, app, completed_expense, caplog, invalid_existing):
    signout = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "signout", "date": "2026-08-03",
        "recipient": "Recipient", "purpose": "Supplies", "mxn": "300",
    }).get_json()["data"]["txn_ids"][0]
    exchange_ids = []
    for _ in range(2):
        response = post(client, csrf, "/api/entries/exchange", {
            "submission_id": sid(), "date": "2026-08-04",
            "source_account": "SAFE", "usd": "17", "mxn": "310",
        })
        assert response.status_code == 200, response.get_json()
        exchange_ids.extend(response.get_json()["data"]["txn_ids"])
    # Model old stored data, including an inactive bad row and legitimate
    # negative receipt change. Only active violations belong in diagnostics.
    conn.execute("UPDATE transactions SET posting_state='void', mxn_centavos=31000"
                 " WHERE txn_id=?", (exchange_ids[1],))
    conn.execute("UPDATE transactions SET mxn_centavos=-10000,"
                 " receipt_face_usd_cents=NULL, receipt_face_mxn_centavos=40000"
                 " WHERE txn_id=?", (completed_expense["transaction"]["txn_id"],))
    if invalid_existing:
        conn.execute("UPDATE transactions SET mxn_centavos=-30000 WHERE txn_id=?",
                     (signout,))
        conn.execute("UPDATE transactions SET usd_cents=0 WHERE txn_id=?",
                     (exchange_ids[0],))
    tables = ("transactions", "transaction_edits", "ledger_state", "submissions")
    before = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
              for table in tables}
    caplog.clear()
    create_app(app.config["DATA_ROOT"], admin_password="x", testing=True)
    diagnostics = [record for record in caplog.records
                   if record.getMessage().startswith("Ledger amount-sign errors")]
    if invalid_existing:
        assert len(diagnostics) == 1
        assert diagnostics[0].levelname == "ERROR"
        message = diagnostics[0].getMessage()
        assert f"'{signout}':" in message
        assert f"'{exchange_ids[0]}':" in message
        assert f"'{exchange_ids[1]}':" not in message
        assert "No amounts were changed" in message
    else:
        assert diagnostics == []
        repo.replay_projected(conn)
    after = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
             for table in tables}
    assert after == before


def test_expense_history_allows_pesos_change(conn, client, csrf, completed_expense):
    transaction = completed_expense["transaction"]
    response = client.patch(f"/api/ledger/{transaction['txn_id']}", json={
        "submission_id": sid(), "expected_version": transaction["version"],
        "usd": "20", "mxn": "-100", "receipt_face_usd": "",
        "receipt_face_mxn": "400", "reason": "Record pesos change received",
    }, headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    result = repo.replay_projected(conn)
    assert result.states["SAFE"].usd == 980_00
    assert result.states["SAFE"].mxn == 1650_00
    assert result.states["SAFE"].basis == 104
    assert result.expense_value == 16


def test_history_edit_without_reason_preserves_id(conn, client, csrf):
    opening(conn)
    listed = client.get("/api/ledger").get_json()["data"]["transactions"]
    assert listed[0]["calc_usd"] is None
    transaction = conn.execute(
        "SELECT txn_id, version FROM transactions WHERE txn_type='opening'"
    ).fetchone()
    url = f"/api/ledger/{transaction['txn_id']}"
    response = client.patch(url, json={
        "submission_id": sid(), "expected_version": transaction["version"],
        "usd": "1200.00"}, headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    updated = conn.execute("SELECT txn_id, usd_cents, version FROM transactions"
                           " WHERE txn_id=?", (transaction["txn_id"],)).fetchone()
    assert updated["txn_id"] == transaction["txn_id"]
    assert updated["usd_cents"] == 1200_00
    assert updated["version"] == transaction["version"] + 1
    edit = conn.execute("SELECT reason FROM transaction_edits WHERE txn_id=?",
                        (transaction["txn_id"],)).fetchone()
    assert edit["reason"] == ""

    moved = client.patch(url, json={
        "submission_id": sid(), "expected_version": updated["version"],
        "date": "2026-07-31"}, headers={"X-CSRF": csrf})
    assert moved.status_code == 200, moved.get_json()
    updated = conn.execute("SELECT version FROM transactions WHERE txn_id=?",
                           (transaction["txn_id"],)).fetchone()

    missing_rate = client.patch(url, json={
        "submission_id": sid(), "expected_version": updated["version"],
        "assigned_rate": ""}, headers={"X-CSRF": csrf})
    assert missing_rate.status_code == 422
    assert missing_rate.get_json()["error"]["code"] == "rate_required"


def test_same_day_order_edit_does_not_require_reason(conn, client, csrf):
    opening(conn)
    signout = new_signout(conn, date="2026-08-01", seq_no=1, purpose="Supplies",
                          usd_cents=100_00)
    txn_id = signout["txn_ids"][0]
    url = f"/api/ledger/{txn_id}"
    detail = client.get(url).get_json()["data"]
    response = client.patch(url, json={
        "submission_id": sid(), "expected_version": detail["transaction"]["version"],
        "same_day_seq": 2}, headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    assert client.get(url).get_json()["data"]["transaction"]["same_day_seq"] == 2
    edit = conn.execute(
        "SELECT reason FROM transaction_edits WHERE txn_id=? ORDER BY edit_id DESC",
        (txn_id,)).fetchone()
    assert edit["reason"] == ""


def test_balances_page_and_api_show_safe_and_signouts(
        client, conn, csrf):
    opening(conn)
    signout = new_signout(conn, purpose="School supplies",
                          usd_cents=100_00, mxn_centavos=0)["voucher_id"]

    page = client.get("/balances")
    assert page.status_code == 200

    data = client.get("/api/balances").get_json()["data"]
    assert Decimal(data["safe"]["usd"]) == 900.00
    assert "bank" not in data
    entry = next(s for s in data["signouts"]
                 if s["voucher_id"] == signout)
    assert entry["open"] is True
    assert Decimal(entry["balance"]["usd"]) == 100.00
    assert "cash remaining" in entry["reasons"]
    assert Decimal(data["totals"]["signout_usd"]) == 100.00
    assert Decimal(data["totals"]["tracked_usd"]) == 1000.00
    assert data["totals"]["open_count"] == 1
    assert Decimal(data["totals"]["open_signout_value_usd"]) == 100


def test_signout_summary_includes_peso_basis_and_mixed_cash(client, conn, csrf):
    opening(conn)
    assert Decimal(client.get("/api/balances").json["data"]["totals"][
        "open_signout_value_usd"]) == 0
    for seq, (usd, mxn) in enumerate([(0, 155_00), (50_00, 775_00)]):
        run_command(conn, sid(), "prepare_signout", lambda c: prepare_signout(
            c, submission_id=sid(), date="2026-08-02", seq_no=seq,
            recipient="Ana", purpose="Supplies", notes="",
            usd_cents=usd, mxn_centavos=mxn))
    data = client.get("/api/balances").json["data"]
    assert data["totals"]["open_count"] == 2
    assert Decimal(data["totals"]["signout_usd"]) == 50
    assert Decimal(data["totals"]["signout_mxn"]) == 930
    assert Decimal(data["totals"]["open_signout_value_usd"]) == 110
    assert [Decimal(s["balance"]["basis_usd"]) for s in data["signouts"]] == [10, 50]
    assert Decimal(data["safe"]["usd"]) == 950
    assert Decimal(data["safe"]["mxn"]) == 620


def test_safe_count_reports_delta_and_persists_nothing(client, conn, csrf):
    opening(conn)
    before = conn.execute(
        "SELECT COUNT(*) FROM transactions").fetchone()[0]
    response = client.post("/api/balances/safe-count",
        json={"usd": "50.00", "mxn": "0"},
        headers={"X-CSRF": csrf})
    assert response.status_code == 200, response.get_json()
    data = response.get_json()["data"]
    assert Decimal(data["book"]["usd"]) == 1000.00
    assert Decimal(data["count"]["usd"]) == 50.00
    assert Decimal(data["delta"]["usd"]) == -950.00
    after = conn.execute(
        "SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert before == after
    for invalid in ("1.234", "NaN", "Infinity", "-1.00"):
        rejected = client.post("/api/balances/safe-count",
            json={"usd": invalid}, headers={"X-CSRF": csrf})
        assert rejected.status_code == 422
        assert rejected.get_json()["error"]["code"] == "bad_amount"


def test_safe_count_correction_is_atomic_persists_context_and_is_idempotent(
        client, conn, csrf):
    opening(conn)
    document(conn, "count-sheet")
    comparison = post(client, csrf, "/api/balances/safe-count", {
        "usd": "990.00", "mxn": "1600.00"}).get_json()["data"]
    submission_id = sid()
    payload = {
        "submission_id": submission_id,
        "date": "2026-09-03",
        "expected_ledger_revision": comparison["ledger_revision"],
        "usd": "990.00", "mxn": "1600.00",
        "reason": "Counted after closing",
        "assigned_rate_milli": 16000,
    }

    response = post(client, csrf, "/api/balances/safe-count/correct", payload)
    assert response.status_code == 200, response.get_json()
    result = response.get_json()["data"]
    assert len(result["txn_ids"]) == 2
    assert {item["currency"] for item in result["movements"]} == {"USD", "MXN"}
    rows = conn.execute(
        "SELECT txn_id, date, description, notes FROM transactions"
        " WHERE txn_id IN (?,?) ORDER BY txn_id", result["txn_ids"]
    ).fetchall()
    assert [row["date"] for row in rows] == ["2026-09-03", "2026-09-03"]
    assert {row["description"] for row in rows} == {"Counted after closing"}
    assert {row["notes"] for row in rows} == {"Safe count · USD", "Safe count · MXN"}
    assert result["count_id"] == result["txn_ids"][0]
    assert conn.execute(
        "SELECT ledger_revision FROM ledger_state WHERE singleton_id=1"
    ).fetchone()[0] == comparison["ledger_revision"] + 1

    # The count waits in Review for its signed sheet, which files on both.
    count_id = result["count_id"]
    [item] = [item for item in client.get("/api/review/worklist").get_json()["data"]["items"]
              if item["kind"] == "count"]
    assert (item["id"], item["badges"], item["usd"], item["mxn"]) == (
        str(count_id), ["Needs count sheet"], "-10.00", "50.00")
    ledger = client.get(f"/api/ledger/{result['txn_ids'][1]}").get_json()["data"]["transaction"]
    assert (ledger["incomplete"], ledger["count_id"]) == (True, count_id)
    sheet = client.get(f"/balances/count/{count_id}/print").get_data(as_text=True)
    for text in (f"Txn-{count_id}", "990.00", "1,600.00", "1,000.00", "1,550.00", "-10.00",
                 "Counted after closing", "Witnessed by"):
        assert text in sheet
    filed = post(client, csrf, f"/api/review/count/{count_id}/complete", {
        "submission_id": sid(), "expected_version": 1, "document_id": "count-sheet"})
    assert filed.status_code == 200, filed.get_json()
    assert conn.execute(
        "SELECT COUNT(*) FROM transaction_documents"
        " WHERE document_id='count-sheet'"
    ).fetchone()[0] == 2
    assert tuple(conn.execute(
        "SELECT state, doc_type FROM documents WHERE document_id='count-sheet'"
    ).fetchone()) == ("filed", "physical_count")
    assert repo.receipt_numbers(conn)["count-sheet"] == f"Txn-{count_id}"
    assert not [item for item in client.get("/api/review/worklist").get_json()["data"]["items"]
                if item["kind"] == "count"]
    safe = repo.replay_projected(conn).states["SAFE"]
    assert (safe.usd, safe.mxn) == (990_00, 1600_00)

    retry = post(client, csrf, "/api/balances/safe-count/correct", payload)
    assert retry.status_code == 200
    assert retry.get_json()["data"] == result
    assert conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE txn_type='adjustment'"
    ).fetchone()[0] == 2


def test_a_matching_safe_count_is_recorded_for_its_sheet(client, conn, csrf):
    opening(conn)
    before = repo.replay_projected(conn).states["SAFE"]
    comparison = post(client, csrf, "/api/balances/safe-count", {
        "usd": "1000.00", "mxn": "1550.00"}).get_json()["data"]
    response = post(client, csrf, "/api/balances/safe-count/correct", {
        "submission_id": sid(), "date": "2026-09-03",
        "expected_ledger_revision": comparison["ledger_revision"],
        "usd": "1000.00", "mxn": "1550.00"})
    assert response.status_code == 200, response.get_json()
    [txn_id] = response.get_json()["data"]["txn_ids"]
    row = conn.execute("SELECT * FROM transactions WHERE txn_id=?", (txn_id,)).fetchone()
    assert (row["txn_type"], row["usd_cents"], row["mxn_centavos"], row["notes"]) == (
        "adjustment", 0, 0, "Safe count")
    assert repo.replay_projected(conn).states["SAFE"] == before
    [item] = [item for item in client.get("/api/review/worklist").get_json()["data"]["items"]
              if item["kind"] == "count"]
    assert item["secondary"] == "Matched"


def test_a_scanned_count_sheet_is_matched_to_its_count(client, conn, csrf):
    from cash.web.qr_capture import record_match
    opening(conn)
    comparison = post(client, csrf, "/api/balances/safe-count", {
        "usd": "1000.00", "mxn": "1550.00"}).get_json()["data"]
    count_id = post(client, csrf, "/api/balances/safe-count/correct", {
        "submission_id": sid(), "date": "2026-09-03",
        "expected_ledger_revision": comparison["ledger_revision"],
        "usd": "1000.00", "mxn": "1550.00"}).get_json()["data"]["count_id"]
    for name in ("scan", "again", "other"):
        document(conn, name)
    matched = record_match(conn, "scan", {"status": "detected", "ids": [f"Txn-{count_id}"]})
    assert (matched["status"], matched["review_url"]) == (
        "matched", f"/review?item=count:{count_id}")
    assert record_match(conn, "again", {"status": "detected", "ids": [f"Txn-{count_id}"]}
                        )["status"] == "duplicate"
    assert record_match(conn, "other", {"status": "detected", "ids": ["Txn-1"]}
                        )["status"] == "unknown"


def test_safe_count_correction_rejects_stale_comparison(client, conn, csrf):
    opening(conn)
    comparison = post(client, csrf, "/api/balances/safe-count", {
        "usd": "990.00", "mxn": "1550.00"}).get_json()["data"]
    assert post(client, csrf, "/api/entries/withdrawal", {
        "submission_id": sid(), "date": "2026-09-03", "usd": "10.00",
        "notes": "Cash received after the count"}).status_code == 200

    response = post(client, csrf, "/api/balances/safe-count/correct", {
        "submission_id": sid(), "date": "2026-09-03",
        "expected_ledger_revision": comparison["ledger_revision"],
        "usd": "990.00", "mxn": "1550.00", "reason": "Short"})
    assert response.status_code == 409
    assert conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE txn_type='adjustment'"
    ).fetchone()[0] == 0


def test_ledger_edits_are_limited_to_fields_of_that_transaction_type(conn, client, csrf):
    opening(conn)
    prepared = post(client, csrf, "/api/vouchers/prepare", {
        "submission_id": sid(), "type": "signout", "date": "2026-08-02",
        "recipient": "Recipient", "purpose": "Supplies", "usd": "100",
    }).get_json()["data"]
    url = f"/api/ledger/{prepared['txn_ids'][0]}"
    before = client.get(url).get_json()["data"]["transaction"]
    moved = client.patch(url, json={
        "submission_id": sid(), "expected_version": before["version"],
        "from_account": "BANK", "reason": "Wrong source"}, headers={"X-CSRF": csrf})
    assert moved.status_code == 422
    assert moved.get_json()["error"]["code"] == "not_editable"
    described = client.patch(url, json={
        "submission_id": sid(), "expected_version": before["version"],
        "description": "Field supplies"}, headers={"X-CSRF": csrf})
    assert described.status_code == 200, described.get_json()


def test_nav_counts_report_records_to_review_and_inbox_documents(conn, client, csrf):
    opening(conn)
    empty = client.get("/api/nav-counts").get_json()["data"]
    assert empty == {"review": 0, "inbox": 0}
    post(client, csrf, "/api/entries/withdrawal", {
        "submission_id": sid(), "date": "2026-09-01", "usd": "50.00", "notes": "ATM"})
    document(conn, "scan-one")
    document(conn, "scan-two")
    counts = client.get("/api/nav-counts").get_json()["data"]
    assert counts == {"review": 1, "inbox": 2}
    page = client.get("/review").get_data(as_text=True)
    assert 'data-nav-count="review"' in page and 'data-nav-count="inbox"' in page


def test_nav_counts_require_the_administrator(app):
    anonymous = app.test_client()
    assert anonymous.get("/api/nav-counts").status_code == 401


def test_safe_count_uses_exact_pool_basis_when_selected(client, conn, csrf):
    from decimal import Decimal
    from cash.prep import create_correction
    from cash.basis import proportional_basis_out

    opening(conn)
    # Mix rates so the pool rate cannot fit in a three-decimal input.
    run_command(conn, sid(), "correction", lambda c: create_correction(
        c, submission_id=sid(), date="2026-08-02", seq_no=None,
        direction="in", mxn_centavos=12345, assigned_rate_milli=17919,
        reason="Additional cash"))
    before = repo.replay_projected(conn).states["SAFE"]
    payload = {"submission_id": sid(), "date": "2026-09-03",
               "expected_ledger_revision": repo.ledger_revision(conn),
               "usd": "1000", "mxn": "1679.45", "reason": "Safe count",
               "use_pool_rate": True}
    response = post(client, csrf, "/api/balances/safe-count/correct", payload)
    assert response.status_code == 200, response.get_json()
    after = repo.replay_projected(conn).states["SAFE"]
    expected = proportional_basis_out(before.basis, before.mxn, 600)
    assert after.basis == before.basis + expected
    rounded_rate = (Decimal(before.mxn) / 100 / before.basis).quantize(Decimal(".001"))
    assert after.basis != before.basis + Decimal(6) / rounded_rate
    row = conn.execute("SELECT assigned_rate_milli FROM transactions WHERE txn_id=?",
                       (response.get_json()["data"]["txn_ids"][0],)).fetchone()
    assert row[0] is None
    retry = post(client, csrf, "/api/balances/safe-count/correct", payload)
    assert retry.get_json() == response.get_json()


def test_only_ledger_corrections_update_the_payment_total(conn, client, csrf):
    opening(conn)
    prepared = run_command(
        conn, sid(), "prepare_direct",
        lambda c: prepare_direct_expense(
            c, submission_id=sid(), date="2026-08-02", seq_no=0,
            recipient="Vendor", purpose="Supplies", notes="Original",
            usd_cents=5000, mxn_centavos=0))
    voucher_id = prepared["voucher_id"]
    response = post(client, csrf, f"/api/review/direct-expense/{voucher_id}/draft", {
        "submission_id": sid(), "expected_version": 1,
        "voucher_notes": "Updated notes", "rows": [
            {"purpose": "Updated purpose", "usd": "50.00", "mxn": "0.00"}]})
    assert response.status_code == 200, response.get_json()
    txn_id = prepared["txn_ids"][0]

    # Ledger corrections cannot bypass Review or remove a payment from its queue.
    coding = client.patch(f"/api/ledger/{txn_id}", headers={"X-CSRF": csrf}, json={
        "submission_id": sid(), "expected_version": 2, "to_account": "EXP_SUPPLIES"})
    assert coding.json["error"]["code"] == "not_editable"

    def correct(version, usd):
        return client.patch(f"/api/ledger/{txn_id}", headers={"X-CSRF": csrf}, json={
            "submission_id": sid(), "expected_version": version, "usd": usd,
            "reason": "Clerical error"})

    assert correct(2, "60").status_code == 200
    edit = conn.execute("SELECT * FROM transaction_edits WHERE reason='Clerical error'").fetchone()
    assert json.loads(edit["before_json"])["usd_cents"] == 5000
    assert json.loads(edit["after_json"])["usd_cents"] == 6000
    detail = client.get(f"/api/review/item/direct_expense/{voucher_id}").json["data"]
    assert detail["review_draft"]["rows"][0]["usd"] == "60.00"
    assert detail["voucher"]["version"] == 3
    assert post(client, csrf, f"/api/review/direct-expense/{voucher_id}/attach-voucher", {
        "submission_id": sid(), "expected_version": 3,
        "document_id": document(conn, "signed")}).status_code == 200
    assert correct(3, "70").json["error"]["code"] == "voucher_filed"
    voucher = conn.execute("SELECT * FROM vouchers WHERE voucher_id=?",
                           (voucher_id,)).fetchone()
    payment = conn.execute("SELECT * FROM transactions WHERE txn_id=?",
                           (prepared["txn_ids"][0],)).fetchone()
    assert voucher["authorized_usd_cents"] == payment["usd_cents"] == 6000
    assert voucher["notes"] == payment["notes"] == "Updated notes"
    assert voucher["purpose"] == payment["description"] == "Updated purpose"
    printed = client.get(f"/voucher/{voucher_id}/print").get_data(as_text=True)
    assert "60.00" in printed
    assert "Updated notes" in printed


def test_signout_canonical_purpose_across_review_ledger_and_print(conn, client, csrf):
    opening(conn)
    created = new_signout(conn, purpose="School tuition", usd_cents=100_00)
    vid, txn = created["voucher_id"], created["txn_ids"][0]
    assert conn.execute("SELECT description FROM transactions WHERE txn_id=?",
                        (txn,)).fetchone()[0] == "School tuition"

    def detail():
        return client.get(f"/api/ledger/{txn}").get_json()["data"]["transaction"]

    def edit(version, **changes):
        return client.patch(f"/api/ledger/{txn}", json={
            "submission_id": sid(), "expected_version": version, **changes},
            headers={"X-CSRF": csrf})

    # Existing records can have a separate description from before this fix.
    conn.execute("UPDATE transactions SET description='Old ledger text' WHERE txn_id=?",
                 (txn,))
    assert detail()["description"] == "School tuition"
    found = client.get("/api/ledger?q=School+tuition").get_json()["data"]
    assert [row["txn_id"] for row in found["transactions"]] == [txn]
    assert found["transactions"][0]["description"] == "School tuition"
    assert client.get("/api/ledger?q=Old+ledger+text").get_json()["data"]["total"] == 0

    unchanged = edit(detail()["version"], description="School tuition", notes="Reviewed")
    assert unchanged.status_code == 200
    evidence = client.get(f"/api/ledger/{txn}").get_json()["data"]["edits"][0]
    assert [change["field"] for change in evidence["changes"]] == ["notes"]
    old_version = detail()["version"]
    changed = client.patch(f"/api/vouchers/{vid}/purpose", json={
        "submission_id": sid(), "expected_version": 1, "purpose": "New tuition"},
        headers={"X-CSRF": csrf})
    assert changed.status_code == 200
    assert detail()["description"] == "New tuition"
    assert edit(old_version, description="Stale purpose").status_code != 200
    version = detail()["version"]
    for invalid in ("", "x" * 101):
        assert edit(version, description=invalid).status_code == 422
        assert detail()["description"] == "New tuition"
    saved = edit(version, description="Correct tuition")
    assert saved.status_code == 200, saved.get_json()
    assert detail()["description"] == "Correct tuition"
    review = client.get(f"/api/review/item/signout/{vid}").get_json()["data"]
    assert review["voucher"]["purpose"] == "Correct tuition"
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == "Correct tuition"
    edits = client.get(f"/api/ledger/{txn}").get_json()["data"]["edits"]
    assert {"field": "description", "before": "New tuition", "after": "Correct tuition"} in edits[0]["changes"]

    document(conn, "signed-canonical")
    attached = post(client, csrf, f"/api/review/signout/{vid}/attach-voucher", {
        "submission_id": sid(), "expected_version": review["voucher"]["version"],
        "document_id": "signed-canonical"})
    assert attached.status_code == 200, attached.get_json()
    assert detail()["purpose_locked"] is True
    locked = edit(detail()["version"], description="Changed after filing")
    assert locked.status_code == 422
    assert locked.get_json()["error"]["code"] == "voucher_filed"
    # A filed purpose included unchanged in the form doesn't block other edits.
    assert edit(detail()["version"], description="Correct tuition", notes="Checked").status_code == 200
    assert printed_tokens(client.get(f"/voucher/{vid}/print"))["PURPOSE"] == "Correct tuition"


def test_signout_recipient_correction_moves_report_to_correct_index(conn, client, csrf):
    opening(conn)
    created = new_signout(conn, recipient="Ana Smit", purpose="Supplies", usd_cents=1000)
    vid, txn = created["voucher_id"], created["txn_ids"][0]
    url = f"/api/ledger/{txn}"
    detail = client.get(url).get_json()["data"]["transaction"]
    assert detail["recipient"] == "Ana Smit"
    result = client.patch(url, json={
        "submission_id": sid(), "expected_version": detail["version"],
        "recipient": "Ana Smith"}, headers={"X-CSRF": csrf})
    assert result.status_code == 200, result.get_json()
    updated = client.get(url).get_json()["data"]
    assert updated["transaction"]["recipient"] == "Ana Smith"
    assert updated["edits"][0]["changes"] == [
        {"field": "recipient", "before": "Ana Smit", "after": "Ana Smith"}]
    assert vid in client.get("/signouts/ana-smith").get_data(as_text=True)
    assert client.get("/signouts/ana-smit").status_code == 404
    assert "/signouts/ana-smith" in client.get(f"/{vid}").get_data(as_text=True)
    assert conn.execute("SELECT name FROM accounts WHERE account_id=?", (vid,)).fetchone()[0] == (
        f"Signout {vid} (Ana Smith)")
