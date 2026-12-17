"""Autosave must preserve edits and never approve an older, hidden value."""

import io
import uuid

from pypdf import PdfWriter

import pytest

from browser_helpers import (answer_confirm, recipient, saved, expect, declare_left,
                             signed_signout, close_row, file_cash_papers)


def ready_row(page, post, *, usd="5", mxn="0", receipt_total=None):
    vid = signed_signout(page, post)["voucher_id"]
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    buffer = io.BytesIO()
    writer.write(buffer)
    statement = page.request.post(f"/{vid}/documents", multipart={"files": {
        "name": "statement.pdf", "mimeType": "application/pdf", "buffer": buffer.getvalue()}}
    ).json()["data"]["documents"][0]["document_id"]
    row = post(f"/{vid}/api/rows", date="2026-09-03", usd=usd, mxn=mxn,
               receipt_total=receipt_total, purpose="Taxi", no_receipt_reason="No paper receipt",
               document_id=statement, document_kind="statement",
               class_code="7.5", expense_account="1000")["rows"][0]
    file_cash_papers(page, vid)
    post(f"/{vid}/api/report/reopen")
    return vid, row


def view(page, vid):
    return page.request.get(f"/{vid}/api/report").json()["data"]


def left_over(page, vid):
    """The cash the report shows is left, as the amounts to return."""
    balance = view(page, vid)["balance"]
    return {"return_usd": balance["usd"], "return_mxn": balance["mxn"]}


def attempt_approval(page, **amounts):
    """Open the approval panel, confirm, and press Approve without waiting for the outcome."""
    close_row(page)
    if page.locator("#er-approve").is_disabled():
        file_cash_papers(page)
        page.reload()
    page.locator("#er-approve").click()
    form = page.locator("#er-approval-form")
    for name, amount in amounts.items():
        if name in ("resolution_note", "date"):
            form.locator(f'[name="{name}"]').fill(amount)
    page.locator("#er-approve-confirm").click()


@pytest.mark.parametrize("admin,invalid", [(True, "local"), (False, "server")])
def test_rejected_edits_survive_collapse_and_block_approval_or_submission(web, admin, invalid):
    page, post, _ = web
    vid, row = ready_row(page, post, mxn="-1" if invalid == "server" else "0",
                         receipt_total="10" if invalid == "server" else None)
    if admin:
        page.goto(f"/{vid}")
        saved(page)
    else:
        recipient(page, vid)
    page.locator(".er-row[data-row] .er-row-open").click()
    field = "usd" if invalid == "local" else "receipt_total"
    value = "12.345" if invalid == "local" else "-1"
    page.locator(f'.er-editor [name="{field}"]').fill(value)
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    expect(page.locator("#er-retry")).to_be_visible()
    close_row(page)
    page.locator(".er-row[data-row] .er-row-open").click()
    expect(page.locator(f'.er-editor [name="{field}"]')).to_have_value(value)
    requests = []
    step = "approve" if admin else "submit"
    page.route(f"**/{vid}/api/report/{step}-calculated", lambda route: (
        requests.append(route.request.url), route.continue_()))
    if admin:
        attempt_approval(page, **left_over(page, vid))
    else:
        close_row(page)
        page.locator("#er-submit").click()
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    assert requests == []
    assert view(page, vid)["rows"][0]["usd"] == "5.00"
    assert view(page, vid)["rows"][0]["posted"] is None
    page.locator(".er-row[data-row] .er-row-open").click()
    page.locator(f'.er-editor [name="{field}"]').fill("12.34")
    saved(page)
    if admin:
        attempt_approval(page, **left_over(page, vid))
    else:
        declare_left(page)
        close_row(page)
        page.locator("#er-submit").click()
    expect(page.locator(f"#er-{step}")).to_be_hidden()
    after = view(page, vid)
    assert after["rows"][0][field] == "12.34"
    assert after["status"] == ("approved" if admin else "submitted")


def test_edits_while_a_save_is_pending_survive_collapse(web):
    page, post, _ = web
    vid, row = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    page.locator(".er-row[data-row] .er-row-open").click()
    requests = []

    def delayed_response(route):
        requests.append(route.request.post_data_json)
        response = route.fetch()
        if len(requests) == 1:
            # The first save is committed but still awaiting acknowledgement.
            page.evaluate('''() => {
                const input = document.querySelector('.er-editor [name="usd"]');
                input.value = '9';
                input.dispatchEvent(new Event('input', {bubbles: true}));
                document.querySelector('#er-tray-done').click();
            }''')
        route.fulfill(response=response)

    page.route(f"**/{vid}/api/rows/{row['id']}", delayed_response)
    page.locator('.er-editor [name="usd"]').fill("6")
    expect(page.locator(".er-editor")).to_have_count(0)
    saved(page)
    assert [request["usd"] for request in requests] == ["6", "9"]
    assert requests[0]["submission_id"] != requests[1]["submission_id"]
    assert requests[1]["rev"] > requests[0]["rev"]
    page.reload()
    saved(page)
    assert view(page, vid)["rows"][0]["usd"] == "9.00"


def test_statement_explanation_survives_edit_and_undo_does_not_resave_the_row(web):
    page, post, _ = web
    vid, row = ready_row(page, post)
    page.goto(f"/{vid}")
    page.locator(".er-row[data-row] .er-row-open").click()
    page.locator('.er-editor [name="purpose"]').fill("Taxi to school")
    saved(page)
    page.locator("[data-remove-receipt]").click()
    expect(page.locator('[name="no_receipt_reason"]')).to_have_value(row["no_receipt_reason"])
    close_row(page)
    page.locator(".undo-toast").get_by_role("button", name="Undo").click()
    saved(page)
    current = view(page, vid)["rows"][0]
    assert current["document_id"] == row["document_id"]
    assert current["no_receipt_reason"] == row["no_receipt_reason"]
    assert current["purpose"] == "Taxi to school"
    assert current["rev"] == row["rev"] + 1


def test_older_row_response_cannot_replace_a_newer_report_snapshot(web):
    page, post, _ = web
    vid, row = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    page.locator(".er-row[data-row] .er-row-open").click()
    responses = []
    def hold_response(route):
        responses.append((route, route.fetch()))
        page.evaluate("window.reviewSaveCommitted = true")

    page.route(f"**/{vid}/api/rows/{row['id']}", hold_response)
    page.locator('.er-editor [name="usd"]').fill("6")
    page.wait_for_function("window.reviewSaveCommitted === true")
    # Opening a second row completes a newer request before the first response arrives.
    close_row(page)
    page.locator("#er-add").click()
    expect(page.locator(".er-row[data-row]")).to_have_count(2)
    expect(page.locator(".er-row[data-row].open")).to_contain_text("New receipt")
    route, response = responses[0]
    route.fulfill(response=response)
    saved(page)
    assert len(view(page, vid)["rows"]) == 2
    expect(page.locator(".er-row[data-row]")).to_have_count(2)
    # Force a re-render, which previously exposed the stale internal snapshot.
    close_row(page)
    page.locator(".er-row[data-row] .er-row-open").first.click()
    expect(page.locator(".er-row[data-row]")).to_have_count(2)
    expect(page.locator('.er-editor [name="usd"]')).to_have_value("6.00")


def test_failed_note_save_blocks_approval_until_it_saves(web):
    page, post, _ = web
    vid, _ = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    requests = []
    allow_retry = False

    def fail_note(route):
        if route.request.method != "PATCH":
            return route.continue_()
        requests.append(route.request.post_data_json)
        if len(requests) == 1:
            route.fetch()  # Committed, but its acknowledgement is lost.
        if allow_retry:
            route.continue_()
        else:
            route.abort()

    page.route(f"**/{vid}/api/report", fail_note)
    page.locator("#er-note").fill("First explanation")
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    page.locator("#er-note").fill("Complete explanation")
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    attempt_approval(page, **left_over(page, vid))
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    assert view(page, vid)["rows"][0]["posted"] is None
    allow_retry = True
    page.locator("#er-retry").click()
    saved(page)
    page.reload()
    saved(page)
    expect(page.locator("#er-note")).to_have_value("Complete explanation")
    assert view(page, vid)["note"] == "Complete explanation"


def test_approval_waits_for_the_pending_note_save(web):
    page, post, _ = web
    vid, _ = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    held = []
    approvals = []

    def hold_note(route):
        if route.request.method != "PATCH":
            return route.continue_()
        held.append((route, route.fetch()))
        page.evaluate("window.reviewNoteCommitted = true")

    page.route(f"**/{vid}/api/report", hold_note)
    page.route(f"**/{vid}/api/report/approve-calculated", lambda route: (
        approvals.append(route.request.url), route.continue_()))
    page.locator("#er-note").fill("Explanation to include with approval")
    page.wait_for_function("window.reviewNoteCommitted === true")
    expect(page.locator("#er-save-state")).to_have_text("Saving…")
    attempt_approval(page, resolution_note="Checked with Ana", **left_over(page, vid))
    page.wait_for_timeout(300)
    assert approvals == []
    assert view(page, vid)["rows"][0]["posted"] is None
    route, response = held[0]
    route.fulfill(response=response)
    expect(page.locator("#er-approve")).to_be_hidden()
    assert view(page, vid)["note"] == "Explanation to include with approval"
    assert len(approvals) == 1


@pytest.mark.parametrize("admin,delete_fails", [(True, False), (False, False), (True, True)])
def test_report_action_waits_for_confirmed_delete(web, admin, delete_fails):
    page, post, _ = web
    vid, row = ready_row(page, post)
    post(f"/{vid}/api/rows", kind="cash_return", usd="50", mxn="100", date="2026-09-03")
    if admin:
        page.goto(f"/{vid}")
        saved(page)
    else:
        recipient(page, vid)
    held, actions = [], []

    def hold_delete(route):
        if route.request.method != "DELETE":
            return route.continue_()
        held.append(route)
        page.evaluate("window.deleteStarted = true")

    step = "approve" if admin else "submit"
    page.route(f"**/{vid}/api/rows/{row['id']}", hold_delete)
    page.route(f"**/{vid}/api/report/{step}-calculated", lambda route: (
        actions.append(route.request.url), route.continue_()))
    page.locator(".er-row[data-row] .er-row-open").first.click()
    page.locator("[data-delete]").click()
    answer_confirm(page)
    page.wait_for_function("window.deleteStarted === true")
    expect(page.locator(".er-row[data-row]")).to_have_count(1)
    if admin:
        attempt_approval(page)
    else:
        close_row(page)
        page.locator("#er-submit").click()
    page.wait_for_timeout(300)
    assert actions == []
    assert view(page, vid)["rows"][0]["posted"] is None
    expect(page.locator("#er-save-state")).to_have_text("Saving…")
    if delete_fails:
        held[0].fulfill(status=409, json={"ok": False, "error": {
            "code": "conflict", "message": "Deletion rejected"}})
        expect(page.locator("#er-message")).to_have_text("Deletion rejected")
        expect(page.locator(".er-row[data-row]")).to_have_count(1)
        assert actions == []
        assert view(page, vid)["status"] == "draft"
    else:
        held[0].continue_()
        if admin:
            # Removing an expense changes the calculated return. Previously
            # signed paper must be replaced before this new amount can close.
            expect(page.locator("#er-message")).to_contain_text("File current signed settlement paperwork")
            assert view(page, vid)["status"] == "draft"
            file_cash_papers(page)
            page.reload()
            attempt_approval(page)
        expect(page.locator(f"#er-{step}")).to_be_hidden()
        after = view(page, vid)
        assert row["id"] not in [item["id"] for item in after["rows"]]
        assert after["status"] == ("approved" if admin else "submitted")
        assert len(actions) == (2 if admin else 1)


@pytest.mark.parametrize("interleaving", ["normal", "lost_response", "note_save"])
def test_conflicting_edits_stay_unsaved_without_overwriting_the_other_screen(web, interleaving):
    page, post, _ = web
    vid, row = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    if interleaving == "note_save":
        held = []
        page.route(f"**/{vid}/api/report", lambda route: held.append(route), times=1)
        with page.expect_request(f"**/{vid}/api/report"):
            page.locator("#er-note").fill("Expenses for school")
    page.locator(".er-row[data-row] .er-row-open").click()
    if interleaving == "lost_response":
        def lose_response(route):
            assert route.fetch().ok
            route.abort()

        page.route(f"**/{vid}/api/rows/{row['id']}", lose_response, times=1)
        page.locator('.er-editor [name="usd"]').fill("6")
        expect(page.locator("#er-retry")).to_be_visible()
        row = view(page, vid)["rows"][0]
    # Another screen saves a newer version, possibly after a lost reply.
    response = page.request.patch(f"/{vid}/api/rows/{row['id']}", data={
        "submission_id": str(uuid.uuid4()), "rev": row["rev"], "usd": "8"})
    assert response.ok
    if interleaving == "note_save":
        # The note response contains $8, but this editor still shows $5.
        held[0].continue_()
        saved(page)
        expect(page.locator('.er-editor [name="usd"]')).to_have_value("5.00")
    page.locator('.er-editor [name="usd"]').fill("9")
    expect(page.locator("#er-message")).to_contain_text("changed on another screen")
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    close_row(page)
    page.locator(".er-row[data-row] .er-row-open").click()
    expect(page.locator('.er-editor [name="usd"]')).to_have_value("9")
    page.locator("#er-tray-retry").click()
    expect(page.locator("#er-save-state")).to_have_text("Changes not saved")
    assert view(page, vid)["rows"][0]["usd"] == "8.00"


def test_note_save_reveals_deleted_row_without_losing_the_open_editor(web):
    page, post, _ = web
    vid, row = ready_row(page, post)
    page.goto(f"/{vid}")
    saved(page)
    held = []
    page.route(f"**/{vid}/api/report", lambda route: held.append(route), times=1)
    with page.expect_request(f"**/{vid}/api/report"):
        page.locator("#er-note").fill("Expenses for school")
    page.locator(".er-row[data-row] .er-row-open").click()
    response = page.request.delete(f"/{vid}/api/rows/{row['id']}", data={
        "submission_id": str(uuid.uuid4()), "rev": row["rev"]})
    assert response.ok
    held[0].continue_()
    expect(page.locator("#er-tray-message")).to_contain_text("deleted on another screen")
    amount = page.locator('.er-editor [name="usd"]')
    expect(amount).to_have_value("5.00")
    expect(amount).to_be_disabled()
    close_row(page)
    expect(page.locator(".er-row[data-row]")).to_have_count(0)
    assert view(page, vid)["rows"] == []


def test_bulk_codes_reject_the_whole_selection_when_one_row_changed_elsewhere(web):
    page, post, _ = web
    vid = signed_signout(page, post)["voucher_id"]
    for purpose in ["Paper", "Ink"]:
        report = post(f"/{vid}/api/rows", purpose=purpose, usd="5")
    page.goto(f"/{vid}")
    page.locator("#er-select-all").check()
    row = report["rows"][1]
    response = page.request.patch(f"/{vid}/api/rows/{row['id']}", data={
        "submission_id": str(uuid.uuid4()), "rev": row["rev"], "class_code": "7.5"})
    assert response.ok
    # An unrelated local save sees the new revision after selection.
    page.locator("#er-note").fill("Office supplies")
    saved(page)
    page.locator("#er-bulk-account").select_option("1000")
    page.locator("#er-bulk-apply").click()
    expect(page.locator("#er-message")).to_contain_text("changed on another screen")
    rows = view(page, vid)["rows"]
    assert [r["expense_account"] for r in rows] == [None, None]
    assert rows[1]["class_code"] == "7.5"
