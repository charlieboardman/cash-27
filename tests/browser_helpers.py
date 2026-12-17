"""Shared actions for real-browser workflows."""
from datetime import datetime
import io
import re
import uuid

import pytest
from pypdf import PdfReader, PdfWriter



playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


def answer_confirm(page, accept=True):
    """Answer the app's own confirmation dialog (it replaced window.confirm)."""
    dialog = page.locator("dialog.confirm-dialog")
    expect(dialog).to_be_visible()
    dialog.locator(f'button[value="{"ok" if accept else "cancel"}"]').click()
    expect(dialog).to_have_count(0)


def prepare(post, kind="direct_expense", recipient="Vendor"):
    amounts = ({"usd": "20", "mxn": "150"}
               if kind == "direct_expense" else {"usd": "50", "mxn": "100"})
    return post("/api/vouchers/prepare", type=kind, date="2026-09-02",
                recipient=recipient, purpose="Supplies", **amounts)


def upload(page, button, name):
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_metadata({"/Title": name})
    buffer = io.BytesIO()
    writer.write(buffer)
    slot = button.removeprefix("Upload ") if button.startswith("Upload ") else None
    with page.expect_file_chooser() as chooser:
        if slot:
            # A document slot in an open record: Attach menu, then Upload.
            menu = page.locator(f'[data-attach-menu$="{slot}"]').first
            menu.locator(".attach-toggle").click()
            menu.locator(".slot-upload").click()
        else:
            if button == "Upload" and page.locator("#browse-evidence").count():
                if not page.locator("#browse-evidence").is_visible():
                    opener = page.locator("#drawer-documents" if page.locator(
                        "#drawer-documents").is_visible() else "#open-documents")
                    opener.click()
            page.get_by_role("button", name=button, exact=True).click()
    chooser.value.set_files({"name": name, "mimeType": "application/pdf",
                             "buffer": buffer.getvalue()})


def open_documents(page):
    """Open the compact-layout document layer; desktop already shows it."""
    for selector in ("#drawer-documents", "#open-documents"):
        button = page.locator(selector)
        if button.count() and button.is_visible():
            button.click()
            return


def choose_from_inbox(page, slot=""):
    """Attach menu, then From inbox: the rail opens to pick a document."""
    if page.locator("#close-documents").is_visible():
        page.locator("#close-documents").click()
    menu = page.locator(f'[data-attach-menu$="{slot}"]' if slot else "[data-attach-menu]").first
    menu.locator(".attach-toggle").click()
    menu.locator(".slot-choose").click()


def signed_signout(page, post, **kwargs):
    """A signout whose signed voucher is already filed, as when the cash was handed over."""
    voucher = prepare(post, kind="signout", **kwargs)
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    buffer = io.BytesIO()
    writer.write(buffer)
    captured = page.request.post("/api/documents/capture-merge", multipart={
        "files": {"name": "voucher.pdf", "mimeType": "application/pdf",
                  "buffer": buffer.getvalue()}}).json()["data"]
    post(f"/api/review/signout/{voucher['voucher_id']}/attach-voucher", expected_version=1,
         document_id=captured["document_id"])
    return voucher


def closed_signout(page, post, **kwargs):
    """A signed signout whose cash all came back and whose signed return
    addendum is filed, so nothing is outstanding."""
    vid = signed_signout(page, post, **kwargs)["voucher_id"]
    post(f"/{vid}/api/rows", kind="cash_return", usd="50", mxn="100")
    approved = post(f"/{vid}/api/report/approve", date="2026-09-03", confirmed=True,
                    return_usd="50", return_mxn="100")
    [addendum] = [row["addendum_id"] for row in approved["paperwork"]["addenda"]]
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    buffer = io.BytesIO()
    writer.write(buffer)
    captured = page.request.post("/api/documents/capture-merge", multipart={
        "files": {"name": "return.pdf", "mimeType": "application/pdf",
                  "buffer": buffer.getvalue()}}).json()["data"]
    post(f"/api/review/addendum/{addendum}/complete", expected_version=1,
         document_id=captured["document_id"])
    return vid


def recipient(page, vid):
    """Sign in as the signout's recipient with the shared password."""
    page.context.clear_cookies()
    page.context.set_extra_http_headers({})
    page.goto(f"/{vid}")
    page.wait_for_url(lambda url: "/user-login?next=" in url)
    page.locator('input[name="password"]').fill("test")
    page.locator('#user-login-form button[type="submit"]').click()
    page.wait_for_url(f"**/{vid}")
    expect(page.locator("#er-save-state")).not_to_be_empty()


def administrator(page):
    """Sign back in as the administrator for API setup and admin pages."""
    csrf = page.context.request.post("/api/login", data={"password": "test"}).json()["data"]["csrf"]
    page.context.set_extra_http_headers({"X-CSRF": csrf})


def close_row(page):
    if page.locator("#er-tray").is_visible():
        page.locator("#er-tray-done").click()


def add_row(page, usd="", mxn="", purpose="Supplies", receipt=True, language="en",
            date="2026-09-03"):
    close_row(page)
    page.locator("#er-add").click()
    editor = page.locator("#er-tray .er-editor")
    expect(editor).to_be_visible()
    if receipt:
        attach_receipt(page, "receipt.pdf", language=language)
        expect(editor.locator(".er-receipt-thumb")).to_be_visible()
    editor.locator('[name="date"]').fill(date)
    editor.locator('[name="usd"]').fill(usd)
    editor.locator('[name="mxn"]').fill(mxn)
    editor.locator('[name="purpose"]').fill(purpose)
    return editor


def attach_receipt(page, *names, language="en", button="Add receipt"):
    """Stage every page in the receipt dialog, then attach them as one PDF."""
    es = language == "es"
    labels = {"Add receipt": "Agregar recibo", "Replace": "Reemplazar",
              "Attach signed statement": "Adjuntar declaración firmada",
              "Attach purchase log": "Adjuntar registro de compras"}
    page.locator("#er-tray .er-editor").get_by_role(
        "button", name=labels[button] if es else button, exact=True).click()
    dialog = page.locator("#er-attach")
    expect(dialog).to_be_visible()
    for name in names:
        upload(page, "Elegir archivos" if es else "Choose files", name)
    expect(dialog.locator(".receipt-page-grid li")).to_have_count(len(names))
    dialog.get_by_role("button", name="Adjuntar" if es else "Attach", exact=True).click()
    expect(dialog).to_be_hidden()


def saved(page, language="en"):
    expect(page.locator("#er-save-state")).to_have_text(
        "Todos los cambios guardados" if language == "es" else "All changes saved")


def code_row(editor, class_code="7.5", account="1000"):
    optional = editor.locator("details:has([name=class_code]):not([open]) summary")
    if optional.count():
        optional.click()
    editor.locator('[name="class_code"]').select_option(class_code)
    editor.locator('[name="expense_account"]').select_option(account)


def declare_cash(page, usd="", mxn="", group="Cash remaining to return", language="en"):
    """Cash is now calculated; check the derived row instead of entering it."""
    close_row(page)
    key = "positive" if group.startswith("Personal") else "return"
    row = page.locator(f'[data-cash-row="{key}"]')
    expect(row).to_be_visible()
    saved(page, language)


def declare_left(page, language="en"):
    close_row(page)
    saved(page, language)


def file_cash_papers(page, vid=None):
    """Perform the signed-paper step before the report can be approved."""
    vid = vid or page.url.rsplit('/', 1)[-1]
    writer=PdfWriter();writer.add_blank_page(612,792)
    buffer=io.BytesIO();writer.write(buffer)
    current=page.request.get(f"/{vid}/api/report").json()["data"]
    if not current["cash_rows"]["settlement_review"]:
        response=page.request.post(f"/{vid}/api/report/submit-calculated",data={"submission_id":str(uuid.uuid4())})
        assert response.ok,response.text()
        current=response.json()["data"]
    for stage in current["cash_rows"]["stages"]:
        if stage["status"]=="filed":continue
        response=page.request.post(f"/{vid}/api/settlement/prepare/{stage['kind']}",data={})
        assert response.ok,response.text()
        response=page.request.post(f"/{vid}/api/settlement/file/{stage['kind']}",multipart={"files":{"name":"signed.pdf","mimeType":"application/pdf","buffer":buffer.getvalue()}})
        assert response.ok,response.text()


def approve(page, **amounts):
    close_row(page)
    file_cash_papers(page)
    page.reload()
    page.locator("#er-approve").click()
    form=page.locator("#er-approval-form")
    expect(form).to_be_visible()
    expect(form.locator("label").filter(has_text="Approver notes")).to_have_count(1)
    for name in ("resolution_note","date"):
        if name in amounts:form.locator(f'[name="{name}"]').fill(amounts[name])
    page.locator("#er-approve-confirm").click()
    expect(page.locator("#er-approve")).to_be_hidden()


def submit_report(page):
    close_row(page)
    page.locator("#er-submit").click()
    expect(page.locator("#er-submit")).to_be_hidden()


@pytest.fixture
def async_web(monkeypatch, request):
    # The browser's real HTTP server queues captures; tests drive a real worker
    # with only the expensive model replaced by a deterministic result.
    monkeypatch.setenv('CASH_QR_ENABLED', '1')
    return request.getfixturevalue('web')
