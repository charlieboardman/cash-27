/* Direct payment coding and serialized saves, including receipt-only autosaves. */
function createReviewPayment({ state, els, queue, slots, markDirty, showMessage,
    wirePrintVoucher, documentName, loadInbox, afterCommit, documentsProcessing }) {
  const esc = cashEsc, { t } = cashI18n;

  const { loadWorklist } = queue;
  const { documentRow, documentList, addReceiptRow, emptyRow, wireDocumentSlots } = slots;

  /* ---- direct-expense rows ---------------------------------------------------- */

  // The payment's fields are shared with the expense report page (row-fields.js).
  // Receipts are documents on the payment, not rows of their own.
  function captureDirectRows() {
    if (state.selectedItem?.kind !== "direct_expense") return;
    const editors = [...els.detail.querySelectorAll(".direct-row")];
    if (!editors.length) return;
    state.directRows = editors.map(editor => cashRowFields.collect(editor));
    state.directNotes = document.getElementById("direct-voucher-notes").value;
  }

  function blankDirectRow() {
    const { voucher, cash } = state.detail;
    return { purpose: voucher.purpose,
      usd: cash?.usd ?? voucher.authorized_usd, mxn: cash?.mxn ?? voucher.authorized_mxn,
      receipt_total: "", class_code: null, expense_account: null, splits: [] };
  }

  /* ---- direct expense -------------------------------------------------------- */

  let directSavePromise = null;

  async function waitForDirectSave() {
    while (directSavePromise) {
      try { await directSavePromise; } catch (_) { /* Unsaved changes stay guarded. */ }
    }
  }

  function directSaveStatus(text) {
    state.directSaveStatus = text;
    const output = els.detail.querySelector("#direct-expense-form .form-status");
    if (output) output.textContent = text;
  }

  function syncDirectSaveControls() {
    const disabled = Boolean(directSavePromise) || documentsProcessing();
    els.detail.querySelectorAll('#direct-expense-form [type="submit"], #print-direct-voucher')
      .forEach(button => { button.disabled = disabled; if (!disabled) button.removeAttribute("title"); });
  }

  async function saveReceiptChanges() {
    if (state.selectedItem?.kind !== "direct_expense") return;
    const detail = state.detail;
    state.receiptsNeedSave = true;
    if (documentsProcessing()) {
      showMessage(t("Document processing…"));
      return;
    }
    state.receiptsNeedSave = false;
    try {
      await saveDirectExpense(false, { automatic: true });
      if (state.detail === detail) els.message.hidden = true;
    } catch (error) {
      showMessage(cashI18n.error(error), "danger");
    }
  }

  // Receipt changes and explicit saves share one queue and the current version.
  // A save only clears edits that were included in its request.
  function saveDirectExpense(finishing, { automatic = false } = {}) {
    const detail = state.detail;
    const save = (directSavePromise || Promise.resolve()).catch(() => {}).then(async () => {
      if (state.detail !== detail) return false;
      const { voucher } = detail;
      const draftUrl = `/api/review/direct-expense/${voucher.voucher_id}/draft`;
      // An unanswered document-only save must be retried with the same payload
      // and ID before a coding save or completion can use its new version.
      if (detail.unansweredReceipts) {
        const saved = await cashCommand(draftUrl, detail.unansweredReceipts);
        voucher.version = saved.version;
        delete detail.unansweredReceipts;
      }
      captureDirectRows();
      if (!automatic && state.directRows.some(cashRowFields.invalid)) {
        throw new Error("Enter amounts with at most two decimal places.");
      }
      directSaveStatus(t("Saving…"));
      const revision = state.editRevision;
      const body = { expected_version: voucher.version,
        use_voucher_as_receipt: state.useVoucherAsReceipt,
        receipt_document_ids: state.stagedReceipts.map(document => document.document_id) };
      if (!automatic) Object.assign(body, { rows: state.directRows, voucher_notes: state.directNotes });
      const voucherAttached = Boolean(state.primaryDocument &&
        ["inbox", "filed"].includes(state.primaryDocument.state));
      // Codes and documents can be saved before the expense is ready to complete.
      if (!finishing || !voucherAttached) {
        body.primary_document_id = voucherAttached ? state.primaryDocument.document_id : null;
        let saved;
        try {
          saved = await cashCommand(draftUrl, body);
        } catch (error) {
          if (automatic && (!error.status || error.status >= 500)) detail.unansweredReceipts = body;
          throw error;
        }
        voucher.version = saved.version;
        if (saved.purpose) voucher.purpose = saved.purpose;
        if (state.detail !== detail) return { completed: false };
        if (!automatic && state.editRevision === revision) state.codingDirty = false;
        state.dirty = state.codingDirty || state.editRevision !== revision;
        if (!automatic) await loadWorklist();
        if (state.detail !== detail) return { completed: false };
        await loadInbox({ background: true });
        window.cashRefreshNavCounts?.();
        if (state.detail === detail) directSaveStatus(state.dirty ? (automatic ? t("Receipts saved. Coding unsaved.") : "") : automatic
          ? t("All changes saved")
          : t(finishing
          ? "Progress saved. Attach the signed voucher to finish. This expense stays in the queue until then."
          : "Progress saved. The expense stays open until completed."));
        return { completed: false };
      }
      body.voucher_document_id = state.primaryDocument.document_id;
      await cashCommand(`/api/review/direct-expense/${voucher.voucher_id}/complete`, body);
      return { completed: true };
    });
    const pending = save.catch(error => {
      if (state.detail === detail) directSaveStatus(cashI18n.error(error));
      throw error;
    }).finally(() => {
      if (directSavePromise === pending) directSavePromise = null;
      syncDirectSaveControls();
    });
    directSavePromise = pending;
    syncDirectSaveControls();
    return pending;
  }

  function renderDirectExpense() {
    const { voucher } = state.detail;
    const receipts = state.stagedReceipts;
    const rows = state.directRows?.length ? state.directRows : [blankDirectRow()];
    const editors = rows.map(row => `<section class="direct-row">
        ${cashRowFields.html(row, { codes: state.options, t,
          show: { date: false, vendor: false, project: true, payment: state.detail.cash },
          purposeMax: 100, purposeDisabled: voucher.purpose_locked })}
      </section>`).join("");
    const voucherToggle = state.primaryDocument ? `<label class="doc-toggle"
        title="${t("Only if the vendor signed the acknowledgment.")}">
        <input type="checkbox" id="use-voucher-as-receipt" ${state.useVoucherAsReceipt ? "checked" : ""}
          ${state.primaryDocument.roles?.includes("support") ? "disabled" : ""}>
        <span>${t("Also file as a receipt")}</span></label>` : "";
    const documents = [
      documentRow({ target: "primary", label: "Voucher", noun: "voucher",
        document: state.primaryDocument, extra: voucherToggle }),
      ...receipts.map((document, index) => documentRow({ target: "support",
        label: t("Receipt {number}", { number: index + 1 }), noun: "receipt", document, staged: true,
        removeClass: "unstage-receipt" })),
      receipts.length ? addReceiptRow() : emptyRow("support", t("Receipt"), "receipt"),
    ];
    els.detail.innerHTML = `<nav class="drawer-record-tools" aria-label="${t("Transaction actions")}">
        <button type="button" class="btn ghost" id="print-direct-voucher">${t("Print voucher")}</button>
      </nav>${documentList(documents)}
      <form id="direct-expense-form" class="review-form">
      <section class="sheet-editor-section">
        ${voucher.purpose_locked ? "" : `<a href="/ledger?txn=${state.detail.cash.txn_id}">${esc(t("Correct payment"))}</a>`}
        ${!state.options.expense_accounts.length ? `<p class="callout danger">${t("No account codes are available.")}</p>` : ""}
        ${!state.options.classes.length ? `<p class="callout danger">${t("No class codes are available. Add one in Settings before completing this expense.")}</p>` : ""}
        ${editors}
        <label><span>${esc(t("Notes"))}</span><textarea id="direct-voucher-notes">${esc(state.directNotes ?? state.detail.review_draft?.voucher_notes ?? voucher.notes ?? "")}</textarea></label>
      </section>
      <div class="row-actions"><output class="form-status" role="alert">${esc(state.directSaveStatus)}</output>
        <button type="submit" class="btn ghost" value="draft" formnovalidate>${esc(t("Save progress"))}</button>
        <button type="submit" class="btn primary">${esc(t("Complete & next"))}</button>
      </div>
      </form>
    `;
    document.getElementById("use-voucher-as-receipt")?.addEventListener("change", event => {
      captureDirectRows();
      state.useVoucherAsReceipt = event.target.checked;
      markDirty();
    });
    const form = document.getElementById("direct-expense-form");
    const markCoding = () => { state.codingDirty = true; markDirty(); };
    form.querySelector("textarea").addEventListener("input", markCoding);
    // The split workspace shows the first receipt, or the voucher.
    const shown = receipts[0] || state.primaryDocument;
    form.querySelectorAll(".direct-row").forEach((editor, index) => {
      cashRowFields.wire(editor, { codes: state.options,
        payment: () => ({ usd: voucher.authorized_usd, mxn: voucher.authorized_mxn }),
        t,
        preview: shown && { url: cashDocumentStream(shown), name: documentName(shown), document: shown },
        onInput: markCoding, onStructure: fields => {
        captureDirectRows();
        state.directRows[index] = fields;
        markCoding();
        renderDirectExpense();
      } });
    });
    wireDocumentSlots(els.detail);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const saveButton = event.submitter || form.querySelector('.btn.primary[type="submit"]');
      if (saveButton.disabled) return;
      try {
        const saved = await saveDirectExpense(saveButton.value !== "draft");
        if (saved?.completed) {
          await afterCommit(t("{id} completed.", { id: voucher.voucher_id }), true);
        }
      } catch (error) {
        els.detail.querySelector(".form-status")?.scrollIntoView({ block: "nearest" });
      }
    });
    wirePrintVoucher("print-direct-voucher", voucher, () => state.dirty, () => saveDirectExpense(false));
    syncDirectSaveControls();
  }

  return { renderDirectExpense, captureDirectRows, saveReceiptChanges,
    waitForDirectSave, syncDirectSaveControls };
}
