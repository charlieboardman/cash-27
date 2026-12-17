"""The approved row-centered design, including compact purchase subrows."""

import io

import pytest
from pypdf import PdfWriter
from browser_helpers import answer_confirm, expect, recipient, saved, signed_signout


def signed_pdf(name="signed.pdf"):
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    writer.add_metadata({"/Title": name})
    stream = io.BytesIO()
    writer.write(stream)
    return {
        "name": name,
        "mimeType": "application/pdf",
        "buffer": stream.getvalue(),
    }


def test_inbox_receipt_opens_new_row_on_signed_signout(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    post(f"/{vid}/api/rows", purpose="Earlier purchase")
    scan = page.request.post("/api/documents/capture-merge", multipart={
        "files": signed_pdf("purchase.pdf")}).json()["data"]["document_id"]
    page.goto(f"/review?document={scan}")
    page.get_by_role("button", name="Add receipt to open signout…").click()
    search = page.get_by_role("searchbox", name="Find an open signout")
    search.fill("unknown")
    expect(page.locator("#document-transaction-results")).to_have_text("No matching open signouts")
    search.fill(vid.lower())
    page.get_by_role("button", name="Add purchase", exact=True).click()
    expect(page.locator("#er-tray")).to_be_visible()
    expect(page.locator('#er-tray [name="purpose"]')).to_have_value("")
    page.reload()
    rows = page.request.get(f"/{vid}/api/report").json()["data"]["rows"]
    assert [row["document_id"] for row in rows] == [None, scan]
    assert page.request.get("/api/documents/inbox").json()["data"]["documents"] == []


@pytest.mark.parametrize("width,language", [(1440, "en"), (390, "es")])
def test_log_subrows_edit_one_purchase_and_sum_once(web, width, language):
    page, post, artifacts = web
    vid = signed_signout(page, post)["voucher_id"]
    page.set_viewport_size({"width": width, "height": 844})
    recipient(page, vid)
    if language == "es":
        page.get_by_role("button", name="Español", exact=True).click()
    page.locator("#er-print-log").click()
    for vendor, amount in [("Mercado", "125.50"), ("Taxi", "74.50")]:
        page.locator("[data-add-purchase]").click()
        expect(page.locator("[data-purchase]")).to_have_count(1)
        expect(page.locator("[data-open-purchase]")).to_have_count(0)
        page.locator('[data-purchase] [name="vendor"]').fill(vendor)
        page.locator('[data-purchase] [name="purpose"]').fill("Supplies")
        page.locator('[data-purchase] [name="mxn"]').fill(amount)
        if vendor == "Mercado":
            page.locator('[data-purchase] [name="usd"]').fill("50")
        page.locator("[data-log-back]").click()
    expect(page.locator("#er-print-statements")).to_be_hidden()
    expect(page.locator("[data-open-purchase]")).to_have_count(2)
    expect(page.locator("[data-purchase]")).to_have_count(0)
    expect(page.locator("[data-log-total]")).to_contain_text("200.00")
    expect(page.locator('[data-cash-row="log"] .er-thumb')).to_have_text("☷")
    expect(page.locator('[data-cash-row="positive"]')).to_have_count(0)
    expect(page.locator("#er-balance")).to_contain_text("100.00")
    expect(page.locator(".er-row[data-row]")).to_have_count(0)
    page.locator('[data-open-purchase="0"]').click()
    page.locator('[name="mxn"]').fill("150.50")
    page.locator("[data-log-back]").click()
    expect(page.locator("[data-log-total]")).to_contain_text("225.00")
    page.locator('[data-open-purchase="1"]').click()
    page.locator("[data-remove-purchase]").click()
    expect(page.locator("[data-open-purchase]")).to_have_count(1)
    expect(page.locator("[data-log-total]")).to_contain_text("150.50")
    assert page.locator(".er-tray-body").evaluate("(e)=>e.scrollWidth<=e.clientWidth")
    page.screenshot(
        path=str(artifacts / f"purchase-subrows-{language}-{width}.png"),
        animations="disabled",
    )
    page.locator("#er-tray-done").click()
    page.reload()
    page.locator('[data-cash-row="log"]').click()
    expect(page.locator("[data-open-purchase]")).to_have_count(1)
    printed = page.request.get(f"/{vid}/purchase-log").text()
    assert "Mercado" in printed and "150.50" in printed
    page.locator("[data-log-delete]").click()
    answer_confirm(page)
    expect(page.locator("#er-tray")).to_be_hidden()
    expect(page.locator('[data-cash-row="log"]')).to_have_count(0)
    assert page.evaluate("[...cashI18n.missing]") == []


def test_admin_can_return_a_misassigned_log_scan_without_losing_purchases(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    log = post(f"/{vid}/api/purchase-log", items=[
        {"date": "2026-09-03", "vendor": "Market", "purpose": "Supplies", "usd": "5"}
    ])["cash_rows"]["log"]
    page.goto(f"/{vid}")
    page.locator('[data-cash-row="log"]').click()
    page.locator("[data-log-file]").set_input_files(signed_pdf())
    page.locator("[data-log-release]").click()
    answer_confirm(page)
    expect(page.locator("#er-tray")).to_be_hidden()
    after = page.request.get(f"/{vid}/api/report").json()["data"]["cash_rows"]["log"]
    assert after["row_id"] == log["row_id"] and after["items"] == log["items"]
    assert after["document"] is None
    assert len(page.request.get("/api/documents/inbox").json()["data"]["documents"]) == 1


def test_voucher_and_addenda_are_dated_and_ordered_with_receipts(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    addendum = post(
        "/api/addenda/prepare",
        voucher_id=vid,
        kind="positive",
        date="2026-09-02",
        usd="0",
        mxn="10",
        reason="More cash",
    )
    for date, purpose in [
        ("2026-09-05", "Later"),
        ("2026-09-03", "Earlier"),
        ("", "Undated"),
    ]:
        post(
            f"/{vid}/api/rows",
            date=date,
            purpose=purpose,
            mxn="10",
            class_code="7.5",
            expense_account="1000",
        )
    recipient(page, vid)
    rows = page.locator("#er-rows .er-row")
    expect(rows).to_have_count(5)
    expect(rows.nth(0)).to_contain_text(vid)
    expect(rows.nth(0)).to_contain_text("2026-09-02")
    expect(rows.nth(1)).to_contain_text(addendum["addendum_id"])
    expect(rows.nth(1)).to_contain_text("2026-09-02")
    expect(rows.nth(2)).to_contain_text("Earlier")
    expect(rows.nth(2)).to_contain_text("2026-09-03")
    expect(rows.nth(3)).to_contain_text("Later")
    expect(rows.nth(3)).to_contain_text("2026-09-05")
    expect(rows.nth(4)).to_contain_text("Undated")


def test_cash_rows_switch_direction_and_require_signed_paper_before_approval(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    captured = page.request.post(
        "/api/documents/capture-merge", multipart={"files": signed_pdf()}
    ).json()["data"]
    post(
        f"/{vid}/api/rows",
        date="2026-09-03",
        purpose="Supplies",
        usd="50",
        mxn="150",
        document_id=captured["document_id"],
        class_code="7.5",
        expense_account="1000",
    )
    page.goto(f"/{vid}")
    page.locator("#er-submit").click()
    expect(page.locator("#er-submit")).to_be_hidden()
    expect(page.locator('[data-cash-row="positive"] .er-thumb')).to_have_text("→")
    expect(page.locator("#er-approve")).to_be_disabled()
    page.locator('[data-cash-row="positive"]').click()
    page.locator("[data-generate]").click()
    page.locator("[data-signed]").set_input_files(signed_pdf())
    expect(page.locator(".er-row-document")).to_be_visible()
    expect(page.locator("#er-tray .er-row-document")).to_have_count(1)
    expect(page.locator("#er-tray [data-file]")).to_have_count(0)
    expect(page.locator("#er-tray [data-file-settlement]")).to_have_count(0)
    page.locator("#er-tray-done").click()
    expect(page.locator("#er-approve")).to_be_enabled()
    expect(page.locator("#er-balance-label")).to_have_text("Remaining")
    expect(page.locator("#er-balance")).to_have_text("USD 0.00 · MXN 0.00")
    expect(page.locator("#er-approve-summary")).to_be_visible()
    page.locator(".er-row[data-row] .er-row-open").click()
    page.locator('.er-editor [name="mxn"]').fill("75")
    saved(page)
    page.locator("#er-tray-done").click()
    expect(page.locator('[data-cash-row="return"] .er-thumb')).to_have_text("←")
    expect(page.locator('[data-cash-row="positive"]')).to_have_count(0)
    expect(page.locator("#er-balance-label")).to_have_text("Remaining")
    expect(page.locator("#er-approve-summary")).to_be_hidden()
    page.locator(".er-row[data-row] .er-row-open").click()
    page.locator('.er-editor [name="mxn"]').fill("100")
    saved(page)
    page.locator("#er-tray-done").click()
    expect(
        page.locator('[data-cash-row="return"],[data-cash-row="positive"]')
    ).to_have_count(0)
    page.locator("#er-approve").click()
    expect(page.locator('[name="confirmed"],[name="reimburse_mxn"]')).to_have_count(0)
    page.locator("#er-approve-confirm").click()
    expect(page.locator("#er-status")).to_have_text("Closed")


@pytest.mark.parametrize("width", [390, 1440])
def test_settlement_appears_after_submission_survives_corrections_and_becomes_history(
    web, width
):
    from browser_helpers import (
        add_row,
        administrator,
        close_row,
        code_row,
        file_cash_papers,
        submit_report,
    )

    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"/{vid}")
    expect(
        page.locator('[data-cash-row="return"],[data-cash-row="positive"]')
    ).to_have_count(0)
    expect(page.locator("#er-submit")).to_be_visible()
    expect(page.locator("#er-approve")).to_be_hidden()
    refused = page.request.post(f"/{vid}/api/settlement/prepare/return", data={})
    assert (
        refused.status == 422
        and refused.json()["error"]["code"] == "report_not_submitted"
    )
    editor = add_row(page, usd="50", mxn="150")
    code_row(editor)
    saved(page)
    close_row(page)
    recipient(page, vid)
    expect(page.locator("#er-balance-label")).to_have_text("Reimbursement due")
    expect(page.locator("#er-balance")).to_have_text("USD 0.00 · MXN 50.00")
    expect(page.locator('[data-cash-row="positive"]')).to_have_count(0)
    submit_report(page)
    expect(page.locator('[data-cash-row="positive"]')).to_have_count(0)
    administrator(page)
    page.goto(f"/{vid}")
    expect(page.locator('[data-cash-row="positive"]')).to_contain_text("50.00")
    file_cash_papers(page)
    page.reload()
    page.locator("#er-corrections").click()
    page.locator("#er-corrections-summary").fill("Check the amount")
    page.locator("#er-corrections-send").click()
    expect(page.locator("#er-status")).to_have_text("Draft")
    expect(page.locator('[data-cash-row="positive"]')).to_contain_text("50.00")
    recipient(page, vid)
    page.locator(".er-row[data-row] .er-row-open").click()
    page.locator('.er-editor [name="mxn"]').fill("200")
    saved(page)
    close_row(page)
    expect(page.locator("#er-balance")).to_contain_text("100.00")
    expect(page.locator('[data-cash-row="positive"]')).to_have_count(0)
    submit_report(page)
    administrator(page)
    page.goto(f"/{vid}")
    expect(page.locator('[data-cash-row="positive"]')).to_contain_text("100.00")
    expect(page.locator("#er-approve")).to_be_disabled()
    file_cash_papers(page)
    page.reload()
    page.locator("#er-approve").click()
    page.locator("#er-approve-confirm").click()
    expect(page.locator("#er-status")).to_have_text("Closed")
    view = page.request.get(f"/{vid}/api/report").json()["data"]
    aid = view["cash_rows"]["advances"][-1]["addendum_id"]
    recipient(page, vid)
    expect(page.locator(f'[data-cash-row="{aid}"]')).to_contain_text("Reimbursement")
    expect(
        page.locator('[data-cash-row="positive"],[data-cash-row="return"]')
    ).to_have_count(0)


def test_admin_submits_an_unused_signout_before_the_return_appears(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    page.goto(f"/{vid}")
    expect(page.locator('[data-cash-row="return"]')).to_have_count(0)
    page.locator("#er-submit").click()
    expect(page.locator('[data-cash-row="return"]')).to_be_visible()
    expect(page.locator("#er-submit")).to_be_hidden()
    expect(page.locator("#er-approve")).to_be_disabled()


@pytest.mark.parametrize("width,language,usd,mxn,label,translated", [
    (1440, "en", "35", "100", "Remaining", "Restante"),
    (390, "es", "35", "100", "Remaining", "Restante"),
    (1440, "en", "65", "100", "Remaining", "Restante"),
    (390, "es", "65", "100", "Remaining", "Restante"),
    (1440, "en", "65", "85", "Remaining", "Restante"),
    (390, "es", "65", "85", "Remaining", "Restante"),
])
def test_filed_settlement_is_complete_and_finishes_in_ledger_order(
    web, width, language, usd, mxn, label, translated
):
    from browser_helpers import administrator

    page, post, artifacts = web
    vid = signed_signout(page, post)["voucher_id"]
    receipt = page.request.post("/api/documents/capture-merge", multipart={
        "files": signed_pdf("expense.pdf")}).json()["data"]["document_id"]
    post(f"/{vid}/api/rows", date="2026-09-03", purpose="Supplies",
         usd=usd, mxn=mxn, document_id=receipt, class_code="7.5", expense_account="1000")
    report = post(f"/{vid}/api/report/submit-calculated")
    row_id = report["rows"][0]["id"]
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"/{vid}")
    expect(page.locator("#er-approve-summary")).to_be_hidden()
    for stage in report["cash_rows"]["stages"]:
        post(f"/{vid}/api/settlement/prepare/{stage['kind']}", date="2026-09-03")
        response = page.request.post(f"/{vid}/api/settlement/file/{stage['kind']}", multipart={
            "files": signed_pdf(f"{stage['kind']}.pdf")})
        assert response.ok, response.text()
    page.reload()
    if language == "es":
        page.get_by_role("button", name="Español", exact=True).click()
    expected_label = translated if language == "es" else label
    expect(page.locator("#er-balance-label")).to_have_text(expected_label)
    expect(page.locator("#er-bar-balance-label")).to_have_text(expected_label)
    complete = "Completo" if language == "es" else "Complete"
    for stage in report["cash_rows"]["stages"]:
        expect(page.locator(f'[data-cash-row="{stage["kind"]}"] .er-flag')).to_have_text(complete)
    direction = "Cash to return" if usd == "35" else "Reimbursement due"
    if language == "es":
        direction = "Efectivo por devolver" if usd == "35" else "Reembolso pendiente"
    expect(page.locator('#er-cash-difference-usd [data-cash="direction"]')).to_have_text(f"{direction} (USD)")
    approve = page.locator("#er-approve-summary")
    expect(approve).to_have_text("Aprobar reporte" if language == "es" else "Approve report")
    expect(approve).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate("[...cashI18n.missing]") == []
    page.screenshot(path=str(artifacts / f"settlement-pending-{language}-{usd}-{mxn}.png"))

    # The recipient sees the same zero remaining without an admin action.
    recipient(page, vid)
    expect(page.locator("#er-balance-label")).to_have_text(expected_label)
    expect(page.locator("#er-approve-summary")).to_have_count(0)
    administrator(page)
    page.goto(f"/{vid}")
    page.locator("#er-approve-summary").click()
    expect(page.locator("#er-approval")).to_be_visible()
    page.locator('#er-approval-form [name="date"]').fill("2026-09-03")
    page.locator("#er-approve-confirm").click()
    expect(page.locator("#er-status")).to_have_text("Cerrado" if language == "es" else "Closed")
    expect(page.locator("#er-balance-label")).to_have_text("Restante" if language == "es" else "Remaining")
    expect(page.locator("#er-balance")).to_have_text("USD 0.00 · MXN 0.00")
    expect(page.locator("#er-approve-summary")).to_be_hidden()
    report = page.request.get(f"/{vid}/api/report").json()["data"]
    expected = ["voucher", row_id] + [item["addendum_id"] for item in report["cash_rows"]["advances"]]
    order = "rows => rows.map(row => row.dataset.row || row.querySelector('[data-cash-row]').dataset.cashRow)"
    assert page.locator("#er-rows > .er-row").evaluate_all(order) == expected
    page.reload()
    expect(page.locator("#er-status")).to_have_text("Cerrado" if language == "es" else "Closed")
    assert page.locator("#er-rows > .er-row").evaluate_all(order) == expected
    recipient(page, vid)
    assert page.locator("#er-rows > .er-row").evaluate_all(order) == expected


def test_same_day_cash_return_can_precede_a_later_expense(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    early = post("/api/addenda/prepare", voucher_id=vid, kind="return",
                 date="2026-09-03", usd="10", mxn="0", reason="Early return")
    paper = page.request.post("/api/documents/capture-merge", multipart={
        "files": signed_pdf("early-return.pdf")}).json()["data"]["document_id"]
    post(f"/api/review/addendum/{early['addendum_id']}/complete", expected_version=1, document_id=paper)
    receipt = page.request.post("/api/documents/capture-merge", multipart={
        "files": signed_pdf("later-expense.pdf")}).json()["data"]["document_id"]
    post(f"/{vid}/api/rows", date="2026-09-03", purpose="Later expense",
         usd="35", mxn="100", document_id=receipt, class_code="7.5", expense_account="1000")
    post(f"/{vid}/api/report/submit-calculated")
    post(f"/{vid}/api/settlement/prepare/return", date="2026-09-03")
    response = page.request.post(f"/{vid}/api/settlement/file/return", multipart={
        "files": signed_pdf("final-return.pdf")})
    assert response.ok, response.text()
    report = post(f"/{vid}/api/report/approve-calculated", date="2026-09-03")
    page.goto(f"/{vid}")
    rows = page.locator("#er-rows > .er-row")
    expect(rows).to_have_count(4)
    expect(rows.nth(0)).to_contain_text("Voucher")
    expect(rows.nth(1)).to_contain_text(early["addendum_id"])
    expect(rows.nth(2)).to_contain_text("Later expense")
    expect(rows.nth(3)).to_contain_text(report["cash_rows"]["advances"][-1]["addendum_id"])


def test_admin_corrects_recipient_on_open_signout(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    page.goto(f"/{vid}")
    page.locator("#er-edit-recipient summary").click()
    form = page.locator("#er-recipient-form")
    form.locator("input").fill("Ana Smith")
    form.locator("button").click()
    expect(page.locator("#er-party")).to_contain_text("Ana Smith")
    expect(page.locator("#er-all-signouts")).to_have_attribute("href", "/signouts/ana-smith")
    recipient(page, vid)
    expect(page.locator("#er-party")).to_contain_text("Ana Smith")
    expect(page.locator("#er-recipient-form")).to_have_count(0)
