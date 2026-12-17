"""Focused browser coverage for the record-centric Review workspace."""

import io
import re

import pytest
from pypdf import PdfWriter

from browser_helpers import answer_confirm, expect, prepare, upload


def capture(page, name, pages=1):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(612, 792)
    contents = io.BytesIO()
    writer.write(contents)
    response = page.request.post("/api/documents/capture-merge", multipart={
        "files": {"name": name, "mimeType": "application/pdf",
                  "buffer": contents.getvalue()}})
    assert response.ok, response.text()
    return response.json()["data"]["document_id"]


@pytest.mark.parametrize("width", [800, 390])
def test_documents_are_an_on_demand_right_slide_over(web, width):
    page, post, _ = web
    voucher = prepare(post)
    page.set_viewport_size({"width": width, "height": 1000})
    page.goto("/review")
    rail = page.locator("#document-rail")
    expect(rail).to_have_attribute("aria-hidden", "true")
    expect(rail).to_be_hidden()
    expect(page.locator("#open-documents")).to_be_visible()

    page.locator(".review-summary-row").filter(
        has_text=voucher["voucher_id"]).click()
    expect(page.locator("#review-drawer")).to_be_visible()
    expect(page.locator("#previous-record")).to_be_visible()
    expect(page.locator("#next-record")).to_be_visible()
    expect(rail).to_have_attribute("aria-hidden", "true")
    assert rail.evaluate("el => getComputedStyle(el).zIndex") == "100"
    if width <= 1200:
        assert page.locator("#review-drawer").evaluate(
            "el => getComputedStyle(el).zIndex") == "95"
    assert page.locator("#review-drawer").evaluate(
        "el => el.scrollWidth <= el.clientWidth + 1")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if width > 1200:
        columns = page.locator("#review-sheet-layout").evaluate(
            "el => getComputedStyle(el).gridTemplateColumns.split(' ').length")
        assert columns == 2
        assert page.locator("#review-drawer").bounding_box()["x"] > page.locator(
            ".review-sheet-pane").bounding_box()["x"]

    upload(page, "Upload", "workspace-receipt.pdf")
    expect(rail).to_have_attribute("aria-hidden", "false")
    expect(rail).to_be_visible()
    expect(page.locator(".document-preview-title > strong")).to_have_text(
        "workspace-receipt.pdf")
    bounds = rail.bounding_box()
    assert bounds["x"] + bounds["width"] == pytest.approx(width, abs=1)
    page.locator("#close-documents").click()
    expect(rail).to_have_attribute("aria-hidden", "true")
    expect(rail).to_be_hidden()

    page.locator("#drawer-documents").click()
    expect(rail).to_be_visible()
    expect(page.locator(".document-preview-title > strong")).to_have_text(
        "workspace-receipt.pdf")
    document_id = page.request.get("/api/documents/inbox").json()["data"][
        "documents"][0]["document_id"]
    page.goto(f"/review?document={document_id}")
    expect(rail).to_have_attribute("aria-hidden", "false")
    expect(rail).to_be_visible()
    expect(page.locator(".document-preview-title > strong")).to_have_text(
        "workspace-receipt.pdf")

    page.goto(f"/review?item=direct_expense:{voucher['voucher_id']}")
    expect(page.locator("#review-drawer-title")).to_have_text(voucher["voucher_id"])
    expect(rail).to_have_attribute("aria-hidden", "true")
    expect(rail).to_be_hidden()


def test_filed_voucher_marked_as_receipt_in_ledger_still_needs_coding(web):
    page, post, _ = web
    voucher = prepare(post)
    vid = voucher["voucher_id"]
    post(f"/api/review/direct-expense/{vid}/attach-voucher", expected_version=1,
         document_id=capture(page, "signed.pdf"))
    page.goto(f"/ledger?txn={voucher['txn_ids'][0]}")
    page.get_by_role("button", name="Also file as a receipt").click()
    expect(page.locator(".drawer-documents")).to_contain_text("Voucher and Receipt")
    expect(page.locator("[data-transaction-status]")).to_contain_text("Incomplete")
    page.get_by_role("link", name="Finish this transaction").click()
    expect(page.locator("#use-voucher-as-receipt")).to_be_checked()
    expect(page.locator("#use-voucher-as-receipt")).to_be_disabled()
    expect(page.locator("#review-drawer-identity")).to_contain_text("Needs codes")


@pytest.fixture
def completed_without_receipt(web):
    page, post, _ = web
    voucher = prepare(post)
    vid = voucher["voucher_id"]
    signed = capture(page, "signed.pdf")
    post(f"/api/review/direct-expense/{vid}/complete", expected_version=1,
         voucher_document_id=signed, rows=[{"usd": "20", "mxn": "150",
                                           "class_code": "7.5", "expense_account": "1000"}])
    return vid, voucher["txn_ids"][0], signed


@pytest.mark.parametrize("language,width", [("en", 1440), ("es", 390)])
def test_reuse_signed_voucher_directly_in_review(web, completed_without_receipt, language, width):
    page, _, _ = web
    vid, txn, signed = completed_without_receipt
    page.set_viewport_size({"width": width, "height": 950})
    page.add_init_script(f"localStorage.setItem('cash-language', '{language}')")
    page.goto("/review")
    page.locator(".review-summary-row").filter(has_text=vid).click()
    es = language == "es"
    panel = page.locator("#review-drawer")
    button = panel.get_by_role("button", name="Archivar también como recibo" if es else
                               "Also file as a receipt", exact=True)
    expect(button).to_be_visible()
    expect(page).to_have_url(re.compile(f"/review\\?item=late_receipt:{vid}$"))
    expect(panel.locator(".doc-open")).to_have_attribute("data-document-id", signed)
    if width < 1200:
        panel.locator(".doc-open").click()
    expect(page.locator("#document-preview .page-viewer-image")).to_be_visible()
    if width < 1200:
        page.locator("#close-documents").click()
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    button.click()
    expect(page.locator("#review-message")).to_have_text(
        f"El vale {vid} también se archivó como recibo." if es else f"{vid} also filed as a receipt.")
    expect(page.locator(".review-summary-row")).to_have_count(0)
    expect(page.locator('[data-review-mode="transactions"] .count-pill')).to_have_text("0")
    expect(page.locator('[data-nav-count="review"]').first).to_have_text("0")
    expect(page).to_have_url(re.compile("/review$"))
    detail = page.request.get(f"/api/ledger/{txn}").json()["data"]
    assert {(d["document_id"], d["role"], d["reference"]) for d in detail["documents"]} == {
        (signed, "voucher", vid), (signed, "support", vid)}
    assert not detail["transaction"]["missing_receipt"]
    assert page.evaluate("[...cashI18n.missing]") == []


def test_missing_receipt_can_still_be_a_separate_scan_in_review(web, completed_without_receipt):
    page, _, _ = web
    vid, txn, signed = completed_without_receipt
    page.goto(f"/review?item=late_receipt:{vid}")
    upload(page, "Upload receipt", "separate.pdf")
    file = page.get_by_role("button", name="File receipt", exact=True)
    expect(file).to_be_enabled()
    expect(page.locator("[data-use-as-receipt]")).to_have_count(0)
    file.click()
    expect(page.locator("#review-message")).to_have_text(f"Receipt filed for {vid}.")
    docs = page.request.get(f"/api/ledger/{txn}").json()["data"]["documents"]
    assert [(d["role"], d["reference"]) for d in docs] == [("voucher", vid), ("support", f"{vid}-R1")]
    assert docs[0]["document_id"] == signed != docs[1]["document_id"]


def test_review_never_files_a_different_scan_than_the_one_previewed(web, completed_without_receipt):
    page, post, _ = web
    vid, txn, signed = completed_without_receipt
    page.goto(f"/review?item=late_receipt:{vid}")
    button = page.get_by_role("button", name="Also file as a receipt")
    expect(button).to_be_visible()
    replacement = capture(page, "replacement.pdf", pages=2)
    post(f"/api/vouchers/{vid}/replace-scan", old_document_id=signed, document_id=replacement)
    button.click()
    expect(page.locator(".voucher-receipt-action output")).to_contain_text("This voucher scan changed")
    assert page.request.get(f"/api/ledger/{txn}").json()["data"]["transaction"]["missing_receipt"]
    page.reload()
    expect(page.locator("#detail .doc-open")).to_have_attribute("data-document-id", replacement)


@pytest.mark.parametrize("language,width", [("en", 1440), ("es", 390)])
def test_reuse_filed_voucher_in_ledger(web, completed_without_receipt, language, width):
    page, _, _ = web
    vid, txn, _ = completed_without_receipt
    page.set_viewport_size({"width": width, "height": 950})
    page.add_init_script(f"localStorage.setItem('cash-language', '{language}')")
    page.goto(f"/review?item=late_receipt:{vid}")
    es = language == "es"
    page.get_by_role("link", name="Abrir en el libro mayor" if es else "Open in ledger").click()
    page.wait_for_url(f"**/ledger?txn={txn}")
    button = page.get_by_role("button", name="Archivar también como recibo" if es else
                              "Also file as a receipt", exact=True)
    expect(page.locator("[data-transaction-status]")).to_be_visible()
    notes = page.locator('#history-edit-form [name="notes"]')
    notes.fill("Unfinished edit")
    button.click()
    link = page.locator(".drawer-documents .document-link")
    role = "Vale y recibo" if es else "Voucher and Receipt"
    expect(link).to_contain_text(role)
    expect(link.locator("strong")).to_have_text(vid)
    expect(button).to_have_count(0)
    expect(page.locator("[data-transaction-status]")).to_have_count(0)
    expect(notes).to_have_value("Unfinished edit")
    expect(page.locator('[data-nav-count="review"]').first).to_have_text("0")
    page.reload()
    expect(link).to_contain_text(role)
    expect(button).to_have_count(0)
    expect(notes).to_have_value("")
    page.goto("/review")
    expect(page.locator("#queue-summary")).to_contain_text("0")
    expect(page.locator(".review-summary-row")).to_have_count(0)


def test_receipt_autosave_leaves_suggested_voucher_for_confirmation(web):
    from cash.db import connect
    from cash.web.qr_capture import record_match

    page, post, artifacts = web
    vid = prepare(post)["voucher_id"]
    scan = capture(page, "signed-voucher.pdf")
    conn = connect(artifacts / "data" / "cash.db")
    try:
        record_match(conn, scan, {"status": "detected", "ids": [vid]})
    finally:
        conn.close()
    page.goto(f"/review?item=direct_expense:{vid}")
    confirm = page.locator("#confirm-suggested-attachment")
    expect(confirm).to_have_text(f"Attach to {vid}")
    upload(page, "Upload receipt", "store-receipt.pdf")
    expect(page.locator("#direct-expense-form .form-status")).to_have_text("All changes saved")
    draft = page.request.get(f"/api/review/item/direct_expense/{vid}").json()["data"]["review_draft"]
    assert draft["primary_document_id"] is None
    assert len(draft["receipt_document_ids"]) == 1
    [remaining] = page.request.get("/api/documents/inbox").json()["data"]["documents"]
    assert remaining["document_id"] == scan
    page.reload()
    confirm.click()
    expect(page.locator("#inbox-count")).to_have_text("0")


def test_queue_need_filters_and_reports_disable_them(web):
    page, post, _ = web
    both = prepare(post)
    codes_only = prepare(post)
    document_id = capture(page, "signed-voucher.pdf")
    post(f"/api/review/direct-expense/{codes_only['voucher_id']}/attach-voucher",
         expected_version=1, document_id=document_id)
    withdrawal = post("/api/entries/withdrawal", date="2026-09-03", usd="80")
    txn_id = str(withdrawal["txn_ids"][0])
    page.goto("/review")
    rows = page.locator(".review-summary-row")
    expect(rows).to_have_count(3)
    expect(page.locator('[data-review-mode="transactions"] .count-pill')).to_have_text("3")
    page.locator("#work-filter").fill("80.00")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(txn_id)
    page.locator("#work-filter").clear()
    need = page.locator("#need-filter")

    need.select_option("documents")
    expect(rows).to_have_count(2)
    expect(page.locator("#worklist")).to_contain_text(both["voucher_id"])
    expect(page.locator("#worklist")).to_contain_text(txn_id)
    expect(page.locator("#worklist")).not_to_contain_text(codes_only["voucher_id"])
    expect(page.locator("#queue-summary")).to_have_text(
        "3 transactions to review · 2 shown")

    need.select_option("codes")
    expect(rows).to_have_count(2)
    expect(page.locator("#worklist")).to_contain_text(both["voucher_id"])
    expect(page.locator("#worklist")).to_contain_text(codes_only["voucher_id"])
    expect(page.locator("#worklist")).not_to_contain_text(txn_id)
    need.select_option("all")
    expect(rows).to_have_count(3)

    need.select_option("codes")
    page.get_by_role("button", name="Expense reports", exact=True).click()
    expect(need).to_be_disabled()
    expect(need).to_be_hidden()
    page.get_by_role("button", name="Transactions", exact=True).click()
    expect(need).to_be_enabled()
    expect(need).to_be_visible()
    expect(need).to_have_value("codes")
    expect(rows).to_have_count(2)

    page.goto("/review?tab=reports")
    expect(page.locator("#work-heading")).to_have_text("Expense reports")
    expect(need).to_be_disabled()
    expect(need).to_be_hidden()


def test_previous_next_and_jk_respect_boundaries_forms_and_dirty_guards(web):
    page, post, _ = web
    for _ in range(3):
        prepare(post)
    items = page.request.get("/api/review/worklist").json()["data"]["items"]
    assert len(items) == 3
    first, second, third = items

    def open_url(item):
        return f"/review?item={item['kind']}:{item['id']}"

    page.goto(open_url(first))
    title = page.locator("#review-drawer-title")
    previous = page.locator("#previous-record")
    following = page.locator("#next-record")
    expect(title).to_have_text(first["id"])
    expect(previous).to_be_disabled()
    expect(following).to_be_enabled()

    following.click()
    expect(title).to_have_text(second["id"])
    expect(page).to_have_url(re.compile(re.escape(open_url(second)) + "$"))
    page.keyboard.press("k")
    expect(title).to_have_text(first["id"])
    page.keyboard.press("j")
    expect(title).to_have_text(second["id"])

    project = page.locator('#direct-expense-form [name="project"]')
    project.fill("Unsaved coding")
    page.get_by_role("button", name="Español", exact=True).click()
    expect(page.locator("#direct-expense-form")).to_contain_text("Guardar avance")
    expect(project).to_have_value("Unsaved coding")
    assert page.evaluate("[...cashI18n.missing]") == []
    page.get_by_role("button", name="English", exact=True).click()
    project.focus()
    page.keyboard.press("j")
    expect(title).to_have_text(second["id"])
    expect(page.locator("dialog.confirm-dialog")).to_have_count(0)
    page.locator("#review-drawer-title").click()
    page.keyboard.press("j")
    dialog = page.locator("dialog.confirm-dialog")
    expect(dialog).to_be_visible()
    page.keyboard.press("k")
    expect(dialog).to_be_visible()
    expect(title).to_have_text(second["id"])
    answer_confirm(page, accept=False)
    expect(title).to_have_text(second["id"])

    following.click()
    answer_confirm(page)
    expect(title).to_have_text(third["id"])
    expect(following).to_be_disabled()
    expect(previous).to_be_enabled()
    page.keyboard.press("k")
    expect(title).to_have_text(second["id"])

    page.locator(".review-summary-row.selected").focus()
    page.keyboard.press("ArrowDown")
    expect(title).to_have_text(third["id"])
    expect(page.locator(".review-summary-row.selected")).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    expect(title).to_have_text(second["id"])
    page.locator("#review-drawer-title").click()
    page.keyboard.press("f")
    expect(page.locator("#work-filter")).to_be_focused()


def test_unselected_queue_uses_compact_columns_and_hides_desktop_documents_button(web):
    page, post, _ = web
    voucher = prepare(post)
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.goto("/review")
    expect(page.locator("#open-documents")).to_be_hidden()
    expect(page.locator(".review-summary-row")).to_have_count(1)
    expect(page.locator("#worklist")).to_contain_text(voucher["voucher_id"])
    assert page.locator(".review-table-scroll").evaluate(
        "el => el.scrollWidth <= el.clientWidth + 1")
    expect(page.locator("#worklist th.col-date")).to_be_hidden()
    expect(page.locator("#worklist th.col-cash").first).to_be_hidden()


@pytest.mark.parametrize("width", [1440, 1920])
def test_documents_stay_beside_the_editor_with_inline_page_controls(web, width):
    page, post, tmp = web
    voucher = prepare(post)
    page.set_viewport_size({"width": width, "height": 1000})
    page.goto(f"/review?item=direct_expense:{voucher['voucher_id']}")
    rail = page.locator("#document-rail")
    expect(rail).to_have_attribute("aria-hidden", "false")
    expect(rail).to_be_visible()
    upload(page, "Upload", "readable-receipt.pdf")
    image = page.locator('.page-viewer-image')
    expect(image).to_be_visible()
    expect(image).to_have_attribute('src', re.compile(r'width=1200'))
    expect(page.locator('#document-preview iframe')).to_have_count(0)
    expect(page.locator('#open-documents')).to_be_hidden()
    expect(page.locator('#drawer-documents')).to_be_hidden()
    expect(page.locator('.page-viewer-toolbar [data-page-step="-1"] svg.icon')).to_have_count(1)
    expect(page.locator('.page-viewer-toolbar [data-zoom="25"] svg.icon')).to_have_count(1)
    drawer = page.locator('#review-drawer')
    left, right = rail.bounding_box(), drawer.bounding_box()
    assert left['x'] + left['width'] <= right['x']
    assert left['width'] >= 500
    page.get_by_role('button', name='Zoom in', exact=True).click()
    expect(page.locator('.page-viewer-scale')).to_have_text('125%')
    page.locator('#direct-expense-form [name="project"]').fill('Reading alongside receipt')
    expect(image).to_be_visible()
    expect(page.locator('.page-viewer-scale')).to_have_text('125%')
    page.get_by_role('button', name='Fit width', exact=True).click()
    expect(page.locator('.page-viewer-scale')).to_have_text('100%')
    for _ in range(8):
        page.get_by_role('button', name='Zoom in', exact=True).click()
    expect(page.locator('.page-viewer-scale')).to_have_text('300%')
    expect(image).to_have_attribute('src', re.compile(r'width=2400'))
    page.get_by_role('button', name='Fit width', exact=True).click()
    expect(page.locator('.page-viewer-scale')).to_have_text('100%')
    expect(image).to_have_attribute('src', re.compile(r'width=1200'))
    page.screenshot(path=str(tmp / 'side-by-side.png'), full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    doc_id = page.request.get('/api/documents/inbox').json()['data']['documents'][0]['document_id']
    rendered = page.request.get(f'/api/documents/{doc_id}/pages/1?width=1200')
    assert rendered.ok and rendered.headers['content-type'] == 'image/png'
    assert page.request.get(f'/api/documents/{doc_id}/pages/2').status == 404
    assert page.request.get(f'/api/documents/{doc_id}/pages/1?width=999999').status == 400


def test_inline_pages_navigation_zoom_and_access_control(web, browser):
    page, _, _ = web
    doc_id = capture(page, 'two-pages.pdf', pages=2)
    page.goto(f'/review?document={doc_id}')
    image = page.locator('.page-viewer-image')
    expect(image).to_be_visible()
    expect(page.get_by_role('button', name='Previous page', exact=True)).to_be_disabled()
    page.get_by_role('button', name='Zoom in', exact=True).click()
    page.get_by_role('button', name='Next page', exact=True).click()
    expect(image).to_have_attribute('src', re.compile(r'/pages/2\?'))
    expect(image).to_be_visible()
    expect(page.locator('.page-viewer-scale')).to_have_text('125%')
    expect(page.get_by_role('button', name='Next page', exact=True)).to_be_disabled()
    page.locator('.page-viewer-page').select_option('1')
    expect(image).to_have_attribute('src', re.compile(r'/pages/1\?'))
    page.route('**/api/documents/*/pages/*', lambda route: route.abort())
    page.get_by_role('button', name='Next page', exact=True).click()
    expect(page.locator('.page-viewer-status')).to_have_text('Preview unavailable')
    retry = page.get_by_role('button', name='Retry', exact=True)
    expect(retry).to_be_visible()
    page.unroute('**/api/documents/*/pages/*')
    retry.click()
    expect(image).to_be_visible()
    expect(page.locator('.page-viewer-status')).to_be_hidden()
    with browser.new_context(base_url=page.url.split('/review')[0]) as anonymous:
        assert anonymous.request.get(f'/api/documents/{doc_id}/pages/1').status == 401
