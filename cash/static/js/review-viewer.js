/* The inbox and preview own their picker, search and new-entry form. */
function createReviewViewer({ state, els, queue, documentName, isStagedHere, pageCount, showMessage,
    leaveDocumentEntry, openDocument, pickDocument, deleteInboxDocument, confirmDocumentAttachment,
    attachDocumentToTransaction, addSignoutReceipt, loadInbox }) {
  const esc = cashEsc, { t } = cashI18n;

  const { itemDescription, matchesItem, keyFor, loadWorklist } = queue;

  function displayDateTime(value) {
    return value ? new Date(value).toLocaleString(cashI18n.language, {
      month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
    }) : t("Unknown time");
  }

  function documentStatus(document) {
    if (cashDocumentPending(document)) return t("Document processing…");
    if (document.processing?.status === "failed") return t("Processing failed; review this document manually.");
    if (document.qr?.status === "matched") return t("Suggested: {id}", { id: document.qr.detected_id });
    return t(document.state === "filed" ? "Filed" : "No match");
  }

  const picker = () => state.documentMode?.kind === "picker" ? state.documentMode : null;
  const entryType = () => state.documentMode?.entry;

  function updateInboxCount() {
    els.inboxCount.textContent = state.inbox.length;
    els.mobileInboxCount.textContent = state.inbox.length;
  }

  function renderEvidenceList() {
    const searchValue = picker()?.query || "";
    const existingForm = document.getElementById("document-entry-form");
    const entryDraft = existingForm && state.documentActionDirty
      && existingForm.dataset.documentId === state.activeDocument?.document_id
      && existingForm.elements.entry_type.value === entryType()
      ? new FormData(existingForm) : null;
    updateInboxCount();
    els.evidenceList.innerHTML = "";
    els.documentPreview.innerHTML = "";
    els.documentPreview.dataset.documentId = state.activeDocument?.document_id || "";
    els.evidenceList.hidden = Boolean(state.activeDocument);
    els.documentPreview.hidden = !state.activeDocument;
    els.evidencePane.querySelector(".inbox-heading").hidden = Boolean(state.activeDocument);
    if (state.activeDocument) {
      const available = state.inbox.some(item => item.document_id === state.activeDocument.document_id);
      els.documentPreview.innerHTML = inlineDocumentViewer(state.activeDocument, available);
      wireInlineDocumentViewer(els.documentPreview, state.activeDocument);
      const search = document.getElementById("document-transaction-search");
      if (search) { search.value = searchValue; renderTransactionMatches(); }
      const form = document.getElementById("document-entry-form");
      if (form && entryDraft) {
        for (const [name, value] of entryDraft) form.elements.namedItem(name).value = value;
      }
      return;
    }
    const documents = state.inbox;
    if (!documents.length) {
      els.evidenceList.innerHTML = `<li class="empty-state compact">
        <strong>${t("The inbox is empty")}</strong></li>`;
      return;
    }
    for (const document of documents) {
      const li = window.document.createElement("li");
      li.dataset.documentId = document.document_id;
      li.innerHTML = `<button type="button" class="evidence-card" draggable="true">
        <span class="document-thumbnail"><span>PDF</span><img loading="lazy" alt=""
          src="/api/documents/${esc(document.document_id)}/thumbnail?v=${esc(document.sha256 || "")}"></span>
        <span class="evidence-copy"><strong>${esc(documentName(document))}</strong>
          ${cashDocumentProcessing(document) || `<span>${esc(documentStatus(document))}</span>`}
          <span>${pageCount(document)} · ${esc(displayDateTime(document.created_at))}</span>
        </span></button>`;
      li.querySelector("img").addEventListener("error", event => { event.target.hidden = true; });
      const card = li.querySelector(".evidence-card");
      card.addEventListener("click", () => {
        if (state.documentPickTarget) pickDocument(document);
        else openDocument(document);
      });
      card.addEventListener("dragstart", event => {
        event.dataTransfer.setData("text/plain", document.document_id);
        event.dataTransfer.effectAllowed = "copy";
      });
      els.evidenceList.appendChild(li);
    }
  }

  function renderDocumentRail() {
    els.layout.classList.toggle("document-reading", Boolean(state.activeDocument));
    renderEvidenceList();
    for (const button of els.detail.querySelectorAll(".doc-open")) {
      const selected = button.dataset.documentId === state.activeDocument?.document_id;
      button.closest(".doc-row").classList.toggle("active", selected);
      if (selected) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
  }

  function inlineDocumentViewer(document, isInbox) {
    const url = cashDocumentStream(document);
    const index = state.inbox.findIndex(item => item.document_id === document.document_id);
    const canFile = isInbox && !isStagedHere(document) && !cashDocumentPending(document);
    const suggested = canFile ? suggestedTransaction(document) : null;
    return `<nav class="document-preview-nav" aria-label="${t("Document navigation")}">
        <button type="button" class="text-button" id="back-to-documents">${cashPageViewer.icon('previous')}<span>${t("Back to documents")}</span></button>
        <span><button type="button" class="btn ghost" id="previous-document" aria-label="${t("Previous document")}" ${index <= 0 ? "disabled" : ""}>${cashPageViewer.icon('previous')}</button>
        <button type="button" class="btn ghost" id="next-document" aria-label="${t("Next document")}" ${index < 0 || index >= state.inbox.length - 1 ? "disabled" : ""}>${cashPageViewer.icon('next')}</button></span>
      </nav>
      <div class="document-preview-title"><strong>${esc(documentName(document))}</strong>
        ${cashDocumentProcessing(document) || `<span>${esc(documentStatus(document))}</span>`}
        <div class="document-preview-tools"><a href="${esc(url)}" ${cashPageViewer.attrs(document)}>${t("Open original")}</a>
        ${isInbox ? `<details class="document-overflow"><summary aria-label="${t("Document actions")}">•••</summary>
          <button type="button" class="text-button danger delete-inbox-document" aria-label="${esc(t("Delete {name}", { name: documentName(document) }))}">${t("Delete document")}</button></details>` : ""}</div>
      </div>
      ${canFile ? documentActions(document, suggested) : ""}
      ${cashPageViewer.markup()}`;
  }

  // Attach an existing record, or create a new one. One filled primary at most;
  // every other choice uses the same block shape.
  function documentActions(document, suggested) {
    const signouts = picker()?.signouts;
    const addReceipt = "Add receipt to open signout…";
    return `<div class="document-attachment-actions">
      ${suggested ? suggestedDocumentMatch(document, suggested) : ""}
      <button type="button" class="btn action-block${suggested ? "" : " primary"}" id="attach-to-transaction">${t(suggested
        ? "Choose another transaction…"
        : "Attach to an existing transaction…")}</button>
      <button type="button" class="btn action-block" id="add-signout-receipt"
        data-i18n="${addReceipt}">${esc(t(addReceipt))}</button>
      <section id="document-transaction-picker" ${picker() ? "" : "hidden"}>
        <label><span>${t(signouts ? "Find an open signout" : "Find an existing transaction")}</span>
          <input type="search" id="document-transaction-search" placeholder="${t(signouts
            ? "Person, purpose, or signout number…" : "Date, type, amount, person, or record…")}" autocomplete="off"></label>
        <div id="document-transaction-results"></div>
      </section>
      <div class="document-create-group">
        <h3 class="document-create-heading">${t("Create a new transaction")}</h3>
        <div class="document-create-actions">
          <button type="button" class="btn action-block record-document-entry" data-entry-type="withdrawal"
                  aria-pressed="${entryType() === "withdrawal"}">
            <span class="create-record-mark" aria-hidden="true">+</span>
            <span class="create-record-label">${t("Bank withdrawal")}</span></button>
          <button type="button" class="btn action-block record-document-entry" data-entry-type="exchange"
                  aria-pressed="${entryType() === "exchange"}">
            <span class="create-record-mark" aria-hidden="true">+</span>
            <span class="create-record-label">${t("Currency exchange")}</span></button>
        </div>
        ${entryType() ? documentEntryForm(document, entryType()) : ""}
      </div>
    </div>`;
  }

  function suggestedDocumentMatch(document, suggested) {
    return `<div class="document-match">
      <span class="document-match-label">${t("Suggested transaction:")}</span>
      <strong>${esc(document.qr.detected_id)}${suggested.type_label ? ` · ${esc(t(suggested.type_label))}` : ""}</strong>
      <button type="button" class="btn action-block primary" id="confirm-suggested-attachment">${esc(t("Attach to {row}", { row: document.qr.detected_id }))}</button>
      ${suggested.kind === "direct_expense" ? `<label class="document-confirm-receipt">
        <input type="checkbox" id="suggested-voucher-as-receipt" ${state.documentReceiptChoices.get(document.document_id) ? "checked" : ""}>
        <span>${t("Also file as a receipt")}</span></label>` : ""}
    </div>`;
  }

  function suggestedTransaction(document) {
    if (document.qr?.status !== "matched" || document.state !== "inbox") return null;
    return state.attachmentTargets.find(item => ["signout", "addendum", "direct_expense", "count", "settlement"].includes(item.kind)
      && (item.kind !== "direct_expense" || item.needs.includes("voucher"))
      && document.qr.detected_id === (item.kind === "count" ? `Txn-${item.id}` : item.id)) || null;
  }

  function renderTransactionMatches() {
    const input = document.getElementById("document-transaction-search");
    if (!input || !picker()) return;
    picker().query = input.value;
    const tokens = input.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    const list = document.getElementById("document-transaction-results");
    const { signouts } = picker();
    if (signouts) {
      const documentId = state.activeDocument.document_id;
      const matches = signouts.filter(item => tokens.every(token =>
        [item.voucher_id, item.recipient, item.purpose].join(" ").toLowerCase().includes(token)));
      list.innerHTML = matches.length ? "" : `<p class="muted">${esc(t(
        signouts.length ? "No matching open signouts" : "No open signouts"))}</p>`;
      for (const item of matches) {
        const result = document.createElement("div");
        result.className = "document-transaction-result";
        result.innerHTML = `<div><strong>${esc(item.recipient)} · ${esc(item.voucher_id)}</strong>
          <span>${esc(item.purpose)}</span></div>
          <button type="button" class="btn ghost">${esc(t("Add purchase"))}</button>`;
        result.querySelector("button").addEventListener("click", event =>
          addSignoutReceipt(item.voucher_id, documentId, event.currentTarget));
        list.appendChild(result);
      }
      return;
    }
    const candidates = state.attachmentTargets.filter(item => matchesItem(item, tokens))
      // The open record comes first.
      .sort((a, b) => (keyFor(b) === state.selectedKey) - (keyFor(a) === state.selectedKey));
    list.innerHTML = candidates.length ? "" : `<p class="muted">${t("No matching transactions awaiting documents.")}</p>`;
    for (const item of candidates) {
      const result = document.createElement("div");
      result.className = "document-transaction-result";
      const summary = `<strong>${esc(t(item.type_label))} · ${esc(item.id)}</strong>
        <span>${esc(item.date)} · USD ${cashMoney(item.usd)} · MXN ${cashMoney(item.mxn)}</span>
        <span>${esc(itemDescription(item))}</span>`;
      // A direct expense can take the document as its voucher or as a receipt.
      const targets = item.kind === "direct_expense"
        ? [...(item.needs.includes("voucher") ? [["primary", "As voucher"]] : []), ["support", "As receipt"]]
        : [["primary", item.kind === "late_receipt" ? "File receipt" : "Attach"]];
      result.innerHTML = `<div>${summary}</div><span class="document-result-actions">${targets.map(([target, label]) =>
        `<button type="button" class="btn ghost" data-target="${target}">${esc(t(label))}</button>`).join("")}</span>`;
      result.querySelectorAll("button").forEach(button => button.addEventListener("click", () =>
        attachDocumentToTransaction(item, button.dataset.target, state.activeDocument, button)));
      list.appendChild(result);
    }
  }

  function wireInlineDocumentViewer(container, document) {
    cashPageViewer.mount(container.querySelector(".page-viewer"), document);
    container.querySelector("#suggested-voucher-as-receipt")?.addEventListener("change", event =>
      state.documentReceiptChoices.set(document.document_id, event.target.checked));
    container.querySelector("#confirm-suggested-attachment")?.addEventListener("click", event =>
      confirmDocumentAttachment(suggestedTransaction(document), document, event.currentTarget));
    container.querySelector("#back-to-documents").addEventListener("click", async () => {
      if (!(await leaveDocumentEntry())) return;
      state.activeDocument = null;
      renderDocumentRail();
    });
    const index = () => state.inbox.findIndex(item => item.document_id === document.document_id);
    container.querySelector("#previous-document").addEventListener("click", () => openDocument(state.inbox[index() - 1]));
    container.querySelector("#next-document").addEventListener("click", () => openDocument(state.inbox[index() + 1]));
    container.querySelector(".delete-inbox-document")?.addEventListener("click", event =>
      deleteInboxDocument(document, event.currentTarget));
    container.querySelector("#attach-to-transaction")?.addEventListener("click", async () => {
      if (!(await leaveDocumentEntry())) return;
      state.documentMode = { kind: "picker" };
      renderEvidenceList();
      window.document.getElementById("document-transaction-search").focus();
    });
    container.querySelector("#add-signout-receipt")?.addEventListener("click", async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const { signouts } = await cashApi("/api/balances");
        if (!button.isConnected || !(await leaveDocumentEntry())) return;
        state.documentMode = { kind: "picker", signouts: signouts.filter(item => item.open) };
        renderEvidenceList();
        window.document.getElementById("document-transaction-search").focus();
      } catch (error) {
        showMessage(cashI18n.error(error), "danger");
      } finally { button.disabled = false; }
    });
    container.querySelector("#document-transaction-search")?.addEventListener("input", renderTransactionMatches);
    container.querySelectorAll(".record-document-entry").forEach(button => {
      button.addEventListener("click", async () => {
        if (!(await leaveDocumentEntry())) return;
        state.documentMode = { kind: "new", entry: button.dataset.entryType };
        renderDocumentRail();
      });
    });
    if (entryType()) wireDocumentEntryForm(document);
  }

  /* ---- document-entry forms (withdrawal / exchange) -------------------------- */

  function cashAccountOptions(selected = "SAFE") {
    return state.options.cash_accounts.map(account =>
      `<option value="${esc(account.account_id)}"${account.account_id === selected
        ? " selected" : ""}>${esc(account.name)} · ${esc(account.account_id)}</option>`).join("");
  }

  function documentEntryForm(inboxDocument, kind) {
    const exchange = kind === "exchange";
    const label = exchange ? "currency exchange" : "bank withdrawal";
    return `<form id="document-entry-form" data-document-id="${esc(inboxDocument.document_id)}" class="review-form document-entry-form">
      <input type="hidden" name="entry_type" value="${kind}">
      <div class="document-entry-heading"><strong>${t(`Create new ${label}`)}</strong>
        <span>${esc(documentName(inboxDocument))}</span></div>
      <div class="form-grid two">
        <label><span>${t("Transaction date")}</span><input type="date" name="date"
          value="${cashToday()}" required></label>
        ${exchange ? `<label><span>${t("Cash source")}</span><select name="source_account">${cashAccountOptions()}</select></label>` : ""}
        <label><span>${t("USD amount")}</span><input name="usd" inputmode="decimal"></label>
        ${exchange ? `<label><span>${t("MXN received")}</span><input name="mxn" inputmode="decimal"></label>` : ""}
        <label class="full"><span>${t("Notes")}</span><textarea name="notes" rows="2"></textarea></label>
      </div><p class="derived-movement">${t(exchange
        ? "USD exchanged for MXN from the selected cash account."
        : "USD moved from the bank to the safe.")}</p>
      <div class="document-entry-actions"><output class="form-status" role="alert"></output>
        <button class="btn primary" type="submit">${t(`Create ${label}`)}</button></div>
    </form>`;
  }

  function wireDocumentEntryForm(inboxDocument) {
    const form = document.getElementById("document-entry-form");
    if (!form) return;
    form.addEventListener("input", () => { state.documentActionDirty = true; });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const data = new FormData(form);
      const kind = data.get("entry_type");
      const body = { date: data.get("date"),
        usd: data.get("usd"), notes: data.get("notes"),
        document_id: inboxDocument.document_id };
      if (kind === "exchange") Object.assign(body, {
        mxn: data.get("mxn"), source_account: data.get("source_account") });
      const status = form.querySelector("output");
      status.textContent = t("Saving…");
      const submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      try {
        await cashCommand(`/api/entries/${kind}`, body);
        state.documentActionDirty = false;
        state.documentMode = null;
        state.activeDocument = null;
        await Promise.all([loadWorklist(), loadInbox()]);
        renderDocumentRail();
        showMessage(t(kind === "exchange" ? "Exchange created." : "Withdrawal created."));
      } catch (error) { status.textContent = cashI18n.error(error); }
      finally { submit.disabled = false; }
    });
  }

  return { renderDocumentRail, updateInboxCount };
}
