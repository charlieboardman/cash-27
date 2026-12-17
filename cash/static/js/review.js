/* Spreadsheet review: a document rail, stable transaction rows, and a
   selected-record workspace.

   Deliberately few paths: one document is selected in the rail; a slot inside
   an open record attaches the selected document (or uploads-and-attaches in
   one step). Receipt changes save with the unfinished expense; completing
   review files its documents. Removed documents can be restored with Undo. */

const els = {
  list: document.querySelector("#worklist tbody"),
  detail: document.getElementById("detail"),
  filter: document.getElementById("work-filter"),
  needFilter: document.getElementById("need-filter"),
  needFilterLabel: document.getElementById("need-filter-label"),
  summary: document.getElementById("queue-summary"),
  empty: document.getElementById("empty-worklist"),
  message: document.getElementById("review-message"),
  inboxCount: document.getElementById("inbox-count"),
  evidenceHeading: document.getElementById("evidence-heading"),
  evidenceList: document.getElementById("evidence-list"),
  documentPreview: document.getElementById("document-preview"),
  drop: document.getElementById("evidence-drop"),
  picker: document.getElementById("evidence-picker"),
  browse: document.getElementById("browse-evidence"),
  cancelPick: document.getElementById("cancel-pick"),
  layout: document.getElementById("review-sheet-layout"),
  workHeading: document.getElementById("work-heading"),
  evidencePane: document.getElementById("document-rail"),
  mobileInboxCount: document.getElementById("mobile-inbox-count"),
  openDocuments: document.getElementById("open-documents"),
  drawerDocuments: document.getElementById("drawer-documents"),
  closeDocuments: document.getElementById("close-documents"),
  drawer: document.getElementById("review-drawer"),
  drawerIdentity: document.getElementById("review-drawer-identity"),
  closeDrawer: document.getElementById("close-review-drawer"),
  previousRecord: document.getElementById("previous-record"),
  nextRecord: document.getElementById("next-record"),
  tabs: [...document.querySelectorAll("[data-review-mode]")],
};

const state = {
  items: [],
  attachmentTargets: [],
  inbox: [],
  options: { expense_accounts: [], classes: [], cash_accounts: [], projects: [] },
  selectedKey: null,
  selectedItem: null,
  detail: null,
  activeDocument: null,
  primaryDocument: null,
  stagedReceipts: [],
  receiptsNeedSave: false,
  directSaveStatus: "",
  editRevision: 0,
  directRows: null,
  directNotes: null,
  codingDirty: false,
  useVoucherAsReceipt: false,
  uploadIntent: null,
  dirty: false,
  purposeDraft: null,
  purposeDirty: false,
  documentMode: null, // transaction picker, signout picker, or one new cash entry
  documentActionDirty: false,
  documentReceiptChoices: new Map(),
  documentPickTarget: null,
  mode: "transactions",
  needFilter: "all",
};

const esc = cashEsc;
const { t } = cashI18n;

function documentName(document) {
  if (!document) return t("Document");
  return document.display_name || `${t("Document")} ${document.document_id.slice(0, 8)}`;
}

function detailDocument(documentId) {
  if (!documentId) return null;
  return state.inbox.find(document => document.document_id === documentId) ||
    state.detail?.documents?.find(document =>
      document.document_id === documentId) || null;
}

function compactReviewLayout() {
  return window.matchMedia("(max-width: 1200px)").matches;
}

function updateEvidenceHeading() {
  if (state.documentPickTarget === "support" ||
      (state.documentPickTarget === "primary" && state.selectedItem?.kind === "late_receipt")) {
    els.evidenceHeading.textContent = "Choose a receipt";
  } else if (state.documentPickTarget === "primary") {
    els.evidenceHeading.textContent = state.selectedItem?.kind === "addendum"
      ? "Choose an addendum" : state.selectedItem?.kind === "count"
      ? "Choose a count sheet" : state.selectedItem?.kind === "exchange"
      ? "Choose an exchange receipt" : state.selectedItem?.kind === "withdrawal"
      ? "Choose a withdrawal receipt" : "Choose a voucher";
  } else {
    els.evidenceHeading.textContent = "Document inbox";
  }
  els.evidenceHeading.textContent = t(els.evidenceHeading.textContent);
  els.evidencePane.classList.toggle("picking", Boolean(state.documentPickTarget));
  els.cancelPick.hidden = !state.documentPickTarget;
}

let documentRailOpener = null;
function openDocumentRail(target = null) {
  if (target && state.documentActionDirty) {
    return afterLeavingDocumentEntry(() => openDocumentRail(target));
  }
  const wasOpen = els.evidencePane.classList.contains("mobile-open");
  if (!wasOpen) documentRailOpener = document.activeElement;
  state.documentPickTarget = target;
  if (target) {
    state.activeDocument = null;
    renderDocumentRail();
  }
  updateEvidenceHeading();
  if (compactReviewLayout()) els.evidencePane.classList.add("mobile-open");
  els.evidencePane.setAttribute("aria-hidden", "false");
  els.openDocuments.setAttribute("aria-expanded", "true");
  els.drawerDocuments.setAttribute("aria-expanded", "true");
  if (!wasOpen && compactReviewLayout()) els.closeDocuments.focus();
}

function closeDocumentRail() {
  const wasOpen = els.evidencePane.classList.contains("mobile-open");
  state.documentPickTarget = null;
  updateEvidenceHeading();
  els.evidencePane.classList.remove("mobile-open");
  syncResponsivePanes();
  if (wasOpen) {
    const fallback = state.selectedItem ? els.drawerDocuments : els.openDocuments;
    const opener = documentRailOpener?.isConnected && documentRailOpener.getClientRects().length
      ? documentRailOpener : fallback;
    opener?.focus();
  }
  documentRailOpener = null;
}

function syncResponsivePanes() {
  if (!compactReviewLayout()) els.evidencePane.classList.remove("mobile-open");
  const open = !compactReviewLayout() || els.evidencePane.classList.contains("mobile-open");
  els.evidencePane.setAttribute("aria-hidden", String(!open));
  els.openDocuments.setAttribute("aria-expanded", String(open));
  els.drawerDocuments.setAttribute("aria-expanded", String(open));
}

// Review messages are brief status updates, so every tone fades.
const showMessage = (text, tone = "success") =>
  cashNotice(els.message, text, tone, { fade: true });

// Undo for removing a staged document belongs to the open record.
let recordUndo = null;
function clearRecordUndo() {
  recordUndo?.settle();
  recordUndo = null;
}

function showUndo(text, onUndo) {
  els.message.hidden = true;
  recordUndo = cashUndoToast({ text, onUndo, undoLabel: t("Undo"), ms: 8000 });
}

async function loadOptions() {
  state.options = await cashApi("/api/review/options");
  document.getElementById("project-options").innerHTML = state.options.projects
    .map(project => `<option value="${esc(project)}"></option>`).join("");
}

let inboxFingerprint = null;
let inboxLoading = false;
async function loadInbox({ background = false } = {}) {
  if (background && (inboxLoading || document.hidden || document.querySelector(".code-picker"))) return;
  inboxLoading = true;
  try {
    const inbox = await cashInbox();
    const fingerprint = JSON.stringify(inbox);
    if (background && fingerprint === inboxFingerprint) return;
    inboxFingerprint = fingerprint;
    const current = state.activeDocument;
    const wasPending = documentsProcessing();
    state.inbox = inbox;
    const refreshed = doc => inbox.find(item => item.document_id === doc?.document_id);
    state.primaryDocument = refreshed(state.primaryDocument) || state.primaryDocument;
    state.stagedReceipts = state.stagedReceipts.map(doc => refreshed(doc) || doc);
    state.activeDocument = refreshed(current) || (current?.state === "filed" || isStagedHere(current) ? current : null);
    if (current && !state.activeDocument) resetDocumentEntry();
    if (!current || els.documentPreview.dataset.documentId !== current.document_id
        || JSON.stringify(current) !== JSON.stringify(state.activeDocument)
        || Boolean(refreshed(current)) !== Boolean(els.documentPreview.querySelector(".delete-inbox-document"))) {
      renderDocumentRail();
    } else {
      // Preserve the viewer's page, zoom, search and unsaved cash form.
      updateInboxCount();
      const index = inbox.findIndex(doc => doc.document_id === current.document_id);
      document.getElementById("previous-document").disabled = index <= 0;
      document.getElementById("next-document").disabled = index < 0 || index >= inbox.length - 1;
    }
    if (wasPending) {
      if (state.selectedItem?.kind === "direct_expense") refreshDirectDocuments();
      else renderDetail();
    }
    if (background) window.cashRefreshNavCounts?.();
  } finally { inboxLoading = false; }
  if (state.receiptsNeedSave) saveReceiptChanges();
}

/* ---- evidence rail ------------------------------------------------------- */

function resetDocumentEntry() {
  state.documentMode = null;
  state.documentActionDirty = false;
}

const confirmDiscard = (title, message) => cashConfirm(t(title), {
  message: t(message), confirmLabel: t("Discard"), cancelLabel: t("Cancel"), danger: true });
const confirmDiscardEntry = () => confirmDiscard("Discard this entry?",
  "The unfinished entry will be lost.");
const confirmDiscardChanges = () => confirmDiscard("Discard unsaved changes?",
  "Your edits to this record have not been saved.");

// Runs proceed() at once, or after the person agrees to discard an unfinished
// entry. Keeps the clean path synchronous for actions that open a file picker.
function afterLeavingDocumentEntry(proceed) {
  if (!state.documentActionDirty) { resetDocumentEntry(); return proceed(); }
  return confirmDiscardEntry().then(agreed => {
    if (!agreed) return undefined;
    resetDocumentEntry();
    return proceed();
  });
}

async function leaveDocumentEntry() {
  if (state.documentActionDirty && !(await confirmDiscardEntry())) return false;
  resetDocumentEntry();
  return true;
}

async function pickDocument(document) {
  const target = state.documentPickTarget;
  state.documentPickTarget = null;
  updateEvidenceHeading();
  await applyDocument(target, document);
  if (!compactReviewLayout()) state.activeDocument = document;
  closeDocumentRail();
  renderDocumentRail();
}

async function openDocument(document) {
  if (!(await leaveDocumentEntry())) return;
  try {
    await loadWorklist();
    state.activeDocument = document;
    renderDocumentRail();
    openDocumentRail();
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
  }
}

async function deleteInboxDocument(document, button) {
  if (!(await cashConfirm(t("Delete this document?"), {
    message: t("{name} will be removed from the inbox.", { name: documentName(document) }),
    confirmLabel: t("Delete"), cancelLabel: t("Cancel"), danger: true }))) return;
  button.disabled = true;
  try {
    await cashApi(`/api/documents/${document.document_id}/discard`, { method: "POST" });
    captureDirectRows();
    const id = document.document_id;
    const wasStaged = isStagedHere(document);
    state.inbox = state.inbox.filter(item => item.document_id !== id);
    if (state.activeDocument?.document_id === id) {
      state.activeDocument = null;
      resetDocumentEntry();
    }
    if (state.primaryDocument?.document_id === id) {
      state.primaryDocument = null;
      state.useVoucherAsReceipt = false;
    }
    state.stagedReceipts = state.stagedReceipts.filter(item => item.document_id !== id);
    if (wasStaged) {
      markDirty();
      renderDetail();
    }
    renderDocumentRail();
    window.cashRefreshNavCounts?.();
    showMessage(t("{name} deleted from the review queue.", { name: documentName(document) }));
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
  } finally {
    button.disabled = false;
  }
}

const fileLateReceipt = (item, doc) => cashCommand(`/api/ledger/${item.txn_id}/receipts`,
  { document_id: doc.document_id });

async function confirmDocumentAttachment(item, document, button) {
  if (!item || cashDocumentPending(document)) return;
  const receiptChoice = item.kind === "direct_expense"
    ? { use_voucher_as_receipt: Boolean(state.documentReceiptChoices.get(document.document_id)) } : {};
  button.disabled = true;
  try {
    if (!(await leaveDocumentEntry())) return;
    if ((state.dirty || state.purposeDirty) && !(await confirmDiscardChanges())) return;
    if (item.kind === "late_receipt") {
      await fileLateReceipt(item, document);
    } else if (item.kind === "settlement") {
      await cashCommand(`/${item.voucher_id}/api/settlement/file/${item.settlement_kind}`, {
        document_id: document.document_id, paper_id: item.id });
    } else {
      const detail = await cashApi(`/api/review/item/${item.kind}/${item.id}`);
      const record = detail.voucher || detail.addendum || detail.transaction;
      const action = ["signout", "direct_expense"].includes(item.kind) ? "attach-voucher" : "complete";
      await cashCommand(`/api/review/${item.kind.replaceAll("_", "-")}/${item.id}/${action}`, {
        expected_version: record.version, document_id: document.document_id, ...receiptChoice });
    }
    state.documentReceiptChoices.delete(document.document_id);
    await afterCommit(t("Attachment confirmed"), false);
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
  } finally { button.disabled = false; }
}

async function attachDocumentToTransaction(item, target, selectedDocument, button) {
  if (["settlement", "late_receipt"].includes(item.kind)) {
    await confirmDocumentAttachment(item, selectedDocument, button);
    return;
  }
  if (!(await leaveDocumentEntry())) return;
  if (state.mode !== "transactions") setMode("transactions");
  if (state.selectedKey !== keyFor(item)) await selectItem(item);
  if (state.selectedKey !== keyFor(item) || !state.detail) return;
  // Direct expenses keep their existing coding and completion checks.
  state.activeDocument = null;
  await applyDocument(target, selectedDocument);
  if (!compactReviewLayout()) state.activeDocument = selectedDocument;
  closeDocumentRail();
  renderDocumentRail();
}

async function addSignoutReceipt(voucherId, documentId, button) {
  button.disabled = true;
  try {
    if ((state.dirty || state.purposeDirty) && !(await confirmDiscardChanges())) return;
    const report = await cashCommand(`/${voucherId}/api/rows`, {
      kind: "expense", date: cashToday(), document_id: documentId,
    });
    const row = report.rows.find(row => row.document_id === documentId);
    state.dirty = state.purposeDirty = false;
    window.location.assign(`/${voucherId}?row=${encodeURIComponent(row.id)}`);
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
  } finally { button.disabled = false; }
}

/* ---- document upload & staging ------------------------------------------- */

function unstageReceipt(documentId) {
  captureDirectRows();
  const removed = state.stagedReceipts.find(document => document.document_id === documentId);
  const undo = undoableRemoval(t("{name} removed.", { name: documentName(removed) }), () => {
    renderDirectExpense();
    saveReceiptChanges();
  });
  state.stagedReceipts = state.stagedReceipts.filter(document =>
    document.document_id !== documentId);
  if (state.activeDocument?.document_id === documentId) {
    state.activeDocument = null;
    renderDocumentRail();
  }
  markDirty();
  renderDirectExpense();
  undo();
  saveReceiptChanges();
}

// Upload a file to the inbox, select it, then use it as the upload intended.
async function uploadThen(file, use) {
  const selected = state.detail;
  showMessage(t("Uploading document…"));
  try {
    const formData = new FormData();
    formData.append("files", file, file.name);
    const created = await cashApi("/api/documents/capture-merge", { method: "POST", formData });
    await loadInbox();
    const uploaded = state.inbox.find(item => item.document_id === created.document_id);
    if (!uploaded) throw new Error("Uploaded document was not found");
    if (selected !== state.detail) return;
    state.activeDocument = uploaded;
    await use(uploaded);
    renderDocumentRail();
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
  }
}

const uploadForSlot = (file, target) => uploadThen(file, uploaded =>
  applyDocument(target, uploaded, { allowProcessing: true }));
const uploadToRail = file => uploadThen(file, () =>
  showMessage(t("Document saved to the inbox and selected.")));

/* ---- row selection -------------------------------------------------------- */

// Forget the open record and everything staged for it.
function clearSelection() {
  clearRecordUndo();
  Object.assign(state, {
    selectedKey: null, selectedItem: null, detail: null, dirty: false,
    purposeDraft: null, purposeDirty: false,
    stagedReceipts: [], primaryDocument: null, directRows: null, directNotes: null, codingDirty: false,
    receiptsNeedSave: false, directSaveStatus: "",
    useVoucherAsReceipt: false, activeDocument: null, documentMode: null,
    documentActionDirty: false, documentPickTarget: null, uploadIntent: null,
  });
}

// The open record and tab live in the URL so reload and shared links work.
function syncUrl() {
  // Built by hand so the address keeps a readable "kind:id" like other links.
  const params = [];
  if (state.selectedKey) params.push(`item=${encodeURIComponent(state.selectedKey).replace(/%3A/gi, ":")}`);
  if (state.mode === "submissions") params.push("tab=reports");
  const search = params.length ? `?${params.join("&")}` : "";
  if (search !== window.location.search) {
    window.history.replaceState(null, "", `${window.location.pathname}${search}`);
  }
}

function markDirty() {
  state.dirty = true;
  state.editRevision += 1;
  state.directSaveStatus = "";
  const output = els.detail.querySelector("#direct-expense-form .form-status");
  if (output) output.textContent = "";
}

async function selectItem(item, { force = false } = {}) {
  await waitForDirectSave();
  if (!force && (state.dirty || state.purposeDirty)
      && !(await confirmDiscardChanges())) return;
  if (!force && !(await leaveDocumentEntry())) return;
  const closing = !force && state.selectedKey === keyFor(item);
  clearSelection();
  if (item.kind === "expense_report") {
    window.location.assign(item.url);
    return;
  }
  if (closing) {
    syncUrl();
    renderWorklist();
    renderDocumentRail();
    return;
  }
  const itemKey = keyFor(item);
  state.selectedItem = item;
  state.selectedKey = itemKey;
  syncUrl();
  renderWorklist();
  els.detail.innerHTML = `<div class="loading-state">${t("Loading item…")}</div>`;
  try {
    const detail = await cashApi(`/api/review/item/${item.kind}/${item.id}`);
    if (state.selectedKey !== itemKey) return;
    state.detail = detail;
    if (item.kind === "late_receipt") state.activeDocument = detail.documents[0] || null;
    if (item.kind === "direct_expense") {
      const draft = detail.review_draft;
      state.directRows = draft?.rows;
      state.useVoucherAsReceipt = Boolean(draft?.use_voucher_as_receipt);
      state.stagedReceipts = (draft?.receipt_document_ids || []).map(detailDocument).filter(Boolean);
      state.primaryDocument = detail.documents.find(document => document.roles?.includes("voucher"))
        || detailDocument(draft?.primary_document_id);
      if (state.primaryDocument?.roles?.includes("support")) state.useVoucherAsReceipt = true;
    }
    if (!state.primaryDocument &&
        ["signout", "addendum", "direct_expense", "count"].includes(item.kind)) {
      const code = item.kind === "count" ? `Txn-${item.id}` : item.id;
      state.activeDocument = state.inbox.find(document =>
        document.qr?.status === "matched" && document.qr.detected_id === code) || null;
      // A direct payment can autosave documents before filing. Preview its
      // suggestion without reserving it until the reviewer chooses it.
      if (item.kind !== "direct_expense") state.primaryDocument = state.activeDocument;
    }
    renderDetail();
    renderDocumentRail();
  } catch (error) {
    if (state.selectedKey !== itemKey) return;
    els.detail.innerHTML = `<div class="empty-state"><strong>${t("Unable to open record")}</strong>
      <span>${esc(cashI18n.error(error))}</span></div>`;
  }
}

/* ---- document slot inside an open row ------------------------------------- */

const pageCount = doc => t(doc.page_count === 1 ? "{count} page" : "{count} pages", { count: doc.page_count || "?" });
const documentShortMeta = doc => [pageCount(doc), doc.qr?.message && t(doc.qr.message)].filter(Boolean).join(" · ");

const isStagedHere = document => Boolean(document) && (
  state.primaryDocument?.document_id === document.document_id ||
  state.stagedReceipts.some(item => item.document_id === document.document_id));

// The Documents list at the top of an open record: one compact row per
// document or missing document. Clicking a document previews it in the left
// pane. An empty row offers an Attach menu (from the inbox, or upload); a file
// or an inbox card can also be dropped on any row.
function documentRow({ target, label, noun, document, staged = false, extra = "",
    removeClass = "remove-document-slot" }) {
  if (!staged) label = t(label);
  if (!document) return emptyRow(target, label, noun);
  const name = documentName(document);
  const active = state.activeDocument?.document_id === document.document_id;
  const drop = document.state === "filed" ? "" : " document-drop-slot";
  return `<li class="doc-row filled${drop}${staged ? " staged-receipt" : ""}${active ? " active" : ""}"
      data-document-slot="${target}">
    <button type="button" class="doc-open" data-document-id="${esc(document.document_id)}"
        aria-label="${esc(t("Preview {label}: {name}", { label, name }))}"${active ? ' aria-current="true"' : ""}>
      <span class="doc-thumb" aria-hidden="true"><span>PDF</span><img loading="lazy" alt=""
        src="/api/documents/${esc(document.document_id)}/thumbnail?v=${esc(document.sha256 || "")}"></span>
      <span class="doc-copy"><strong class="doc-label">${esc(label)}</strong>
        <span class="doc-name" title="${esc(name)}">${esc(name)}</span>
        <span class="doc-meta">${esc(documentShortMeta(document))}</span></span>
    </button>
    ${document.state === "filed" ? "" : `<button type="button" class="text-button danger ${removeClass}" data-document-slot="${target}"
        data-document-id="${esc(document.document_id)}"
        aria-label="${esc(t("Remove {name}", { name: label }))}">${t("Remove")}</button>`}
    ${document.state === "filed" && document.doc_type === "voucher" ? cashReplaceScan.menu(document.document_id) : ""}
    ${cashDocumentProcessing(document)}${extra}
  </li>`;
}

function attachMenu(target, noun, another = false) {
  const name = t(noun);
  const toggleLabel = another ? t("Add another receipt") : t("Attach {name}", { name });
  return `<div class="attach-menu" data-attach-menu="${esc(noun)}">
    <button type="button" class="btn ghost attach-toggle" aria-haspopup="true" aria-expanded="false"
        aria-label="${esc(toggleLabel)}">${another ? `+ ${toggleLabel}` : t("Attach")}</button>
    <div class="attach-options" hidden>
      <button type="button" class="slot-choose" data-document-slot="${target}"
          aria-label="${esc(t("Choose {name} from inbox", { name }))}">${t("From inbox…")}</button>
      <button type="button" class="slot-upload" data-document-slot="${target}"
          aria-label="${esc(t("Upload {name}", { name }))}">${t("Upload…")}</button>
    </div></div>`;
}

function emptyRow(target, label, noun) {
  return `<li class="doc-row empty document-drop-slot" data-document-slot="${target}">
    <span class="doc-copy"><strong class="doc-label">${esc(label)}</strong>
      <span class="doc-none">${t("None yet")}</span></span>
    ${attachMenu(target, noun)}
  </li>`;
}

// The link that follows the receipts already added.
function addReceiptRow() {
  return `<li class="doc-row add document-drop-slot" data-document-slot="support">
    ${attachMenu("support", "receipt", true)}
  </li>`;
}

const documentList = rows => `<section class="doc-list" aria-label="${t("Documents")}">
  <ul>${rows.join("")}</ul></section>`;

function closeAttachMenus(except = null) {
  document.querySelectorAll(".attach-menu").forEach(menu => {
    if (menu === except) return;
    menu.querySelector(".attach-options").hidden = true;
    menu.querySelector(".attach-toggle").setAttribute("aria-expanded", "false");
  });
}
// Rendering a record rebuilds its documents. An attach menu that is open
// meanwhile, such as when a background refresh lands, is reopened in place.
function openAttachMenus() {
  return [...els.detail.querySelectorAll(".attach-options:not([hidden])")].map(options => {
    const menu = options.closest(".attach-menu");
    const noun = menu.dataset.attachMenu;
    return { noun, focused: menu.contains(document.activeElement),
      index: [...els.detail.querySelectorAll(`.attach-menu[data-attach-menu="${CSS.escape(noun)}"]`)]
        .indexOf(menu) };
  });
}
function reopenAttachMenus(opened) {
  for (const { noun, index, focused } of opened) {
    const menu = [...els.detail.querySelectorAll(
      `.attach-menu[data-attach-menu="${CSS.escape(noun)}"]`)][index];
    if (!menu) continue;
    menu.querySelector(".attach-options").hidden = false;
    menu.querySelector(".attach-toggle").setAttribute("aria-expanded", "true");
    if (focused) menu.querySelector(".attach-options button").focus({ preventScroll: true });
  }
}
document.addEventListener("click", event => {
  if (!event.target.closest(".attach-menu")) closeAttachMenus();
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  const open = document.querySelector(".attach-options:not([hidden])");
  if (!open) return;
  const toggle = open.parentElement.querySelector(".attach-toggle");
  closeAttachMenus();
  toggle.focus();
  event.stopPropagation();
}, true);

// Removing a staged document is undoable: nothing was filed, so Undo puts the
// same documents back.
function undoableRemoval(text, restoreState) {
  const snapshot = { primary: state.primaryDocument, receipts: [...state.stagedReceipts],
    voucherAsReceipt: state.useVoucherAsReceipt };
  return () => showUndo(text, () => {
    captureDirectRows();
    Object.assign(state, { primaryDocument: snapshot.primary, stagedReceipts: snapshot.receipts,
      useVoucherAsReceipt: snapshot.voucherAsReceipt });
    markDirty();
    restoreState();
  });
}

function previewRecordDocument(documentId) {
  const found = detailDocument(documentId) ||
    [state.primaryDocument, ...state.stagedReceipts].find(item => item?.document_id === documentId);
  if (!found) return;
  captureDirectRows();
  openDocument(found);
}

function wireDocumentSlots(root) {
  root.querySelectorAll('[data-replace-scan]').forEach(button => {
    button.addEventListener('click', async () => {
      button.closest('details').open = false;
      await waitForDirectSave();
      if (state.dirty && !(await confirmDiscardChanges())) return;
      const item = state.selectedItem;
      const doc = detailDocument(button.dataset.replaceScan);
      if (await cashReplaceScan.open(state.detail.voucher.voucher_id, doc)) {
        await selectItem(item, { force: true });
        await loadInbox();
        window.cashRefreshNavCounts?.();
      }
    });
  });
  root.querySelectorAll(".doc-thumb img").forEach(image =>
    image.addEventListener("error", () => { image.hidden = true; }));
  root.querySelectorAll(".doc-open").forEach(button =>
    button.addEventListener("click", () => previewRecordDocument(button.dataset.documentId)));
  root.querySelectorAll(".attach-toggle").forEach(toggle => {
    toggle.addEventListener("click", () => {
      const menu = toggle.parentElement;
      const options = menu.querySelector(".attach-options");
      const opening = options.hidden;
      closeAttachMenus(menu);
      options.hidden = !opening;
      toggle.setAttribute("aria-expanded", String(opening));
      if (opening) options.querySelector("button").focus();
    });
  });
  root.querySelectorAll(".slot-upload").forEach(button => {
    button.addEventListener("click", () => {
      closeAttachMenus();
      afterLeavingDocumentEntry(() => {
        state.uploadIntent = button.dataset.documentSlot;
        els.picker.value = "";
        els.picker.click();
      });
    });
  });
  root.querySelectorAll(".slot-choose").forEach(button => {
    button.addEventListener("click", () => {
      closeAttachMenus();
      captureDirectRows();
      openDocumentRail(button.dataset.documentSlot);
    });
  });
  root.querySelectorAll(".remove-document-slot").forEach(button => {
    button.addEventListener("click", () => {
      if (button.dataset.documentSlot !== "primary") return;
      captureDirectRows();
      const undo = undoableRemoval(t("{name} removed.", { name: documentName(state.primaryDocument) }), renderDetail);
      state.primaryDocument = null;
      state.useVoucherAsReceipt = false;
      markDirty();
      renderDetail();
      undo();
    });
  });
  root.querySelectorAll(".unstage-receipt").forEach(button => {
    button.addEventListener("click", () => unstageReceipt(button.dataset.documentId));
  });
  root.querySelectorAll(".document-drop-slot").forEach(slot => {
    slot.addEventListener("dragover", event => {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      slot.classList.add("dragging");
    });
    slot.addEventListener("dragleave", event => {
      if (!slot.contains(event.relatedTarget)) slot.classList.remove("dragging");
    });
    slot.addEventListener("drop", async event => {
      event.preventDefault();
      event.stopPropagation();
      slot.classList.remove("dragging");
      const target = slot.dataset.documentSlot;
      const file = event.dataTransfer.files[0];
      if (file) {
        await uploadForSlot(file, target);
        return;
      }
      const documentId = event.dataTransfer.getData("text/plain");
      const dropped = state.inbox.find(item => item.document_id === documentId);
      if (dropped) {
        await applyDocument(target, dropped);
        if (!compactReviewLayout()) state.activeDocument = dropped;
        closeDocumentRail();
        renderDocumentRail();
      }
    });
  });
}

async function applyDocument(target, document, { allowProcessing = false } = {}) {
  if (cashDocumentPending(document) && !allowProcessing) {
    showMessage(t("Document processing… Please wait before attaching it."));
    return;
  }
  if (!state.detail || !document) {
    showMessage(t("Choose a document first."), "warning");
    return;
  }
  if (!state.inbox.some(item => item.document_id === document.document_id)) {
    showMessage(t("That document has already been filed."), "warning");
    return;
  }
  const receipt = target === "support";
  if (receipt && state.selectedItem.kind !== "direct_expense") return;
  if (!receipt && state.primaryDocument?.state === "filed") {
    showMessage(t("This voucher is already filed"), "warning");
    return;
  }
  if (isStagedHere(document)) {
    const sameSlot = receipt ? state.stagedReceipts.some(doc => doc.document_id === document.document_id)
      : state.primaryDocument?.document_id === document.document_id;
    showMessage(t(!sameSlot
      ? "The voucher and a separate receipt must be different documents."
      : "That document is already staged here."), "warning");
    return;
  }
  captureDirectRows();
  clearRecordUndo();
  if (receipt) state.stagedReceipts.push(document);
  else state.primaryDocument = document;
  markDirty();
  renderDetail();
  if (receipt) await saveReceiptChanges();
}

function documentsProcessing() {
  return [state.primaryDocument, ...state.stagedReceipts].some(cashDocumentPending);
}

// Only the file changed. Leave form controls (including focus and selection) intact.
function refreshDirectDocuments() {
  for (const button of els.detail.querySelectorAll(".doc-open")) {
    const doc = detailDocument(button.dataset.documentId);
    if (!doc || cashDocumentPending(doc)) continue;
    const name = button.querySelector(".doc-name");
    name.title = name.textContent = documentName(doc);
    button.querySelector(".doc-meta").textContent = documentShortMeta(doc);
    const img = button.querySelector("img");
    img.hidden = false;
    img.src = `/api/documents/${doc.document_id}/thumbnail?v=${encodeURIComponent(doc.sha256 || "")}`;
    const spinner = button.closest(".doc-row").querySelector(".document-processing");
    if (spinner) spinner.outerHTML = cashDocumentProcessing(doc);
  }
  syncDirectSaveControls();
}

function wirePrintVoucher(id, voucher, dirty, save) {
  const printButton = document.getElementById(id);
  printButton.addEventListener("click", async () => {
    const url = `/voucher/${encodeURIComponent(voucher.voucher_id)}/print`;
    if (!dirty()) {
      window.open(url, "_blank", "noopener");
      return;
    }
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    printButton.disabled = true;
    try {
      if (await save()) {
        if (tab) tab.location.replace(url);
        else window.location.assign(url);
      } else if (tab) {
        tab.close();
      }
    } catch (error) {
      if (tab) tab.close();
      showMessage(cashI18n.error(error), "danger");
    } finally {
      printButton.disabled = false;
    }
  });
}

/* ---- receipt for an already coded payment --------------------------------- */

function renderLateReceipt() {
  const item = state.selectedItem;
  const detail = state.detail;
  const [signed] = detail.documents;
  // The only editable slot here is a separate receipt. The filed voucher
  // stays available for preview even while that receipt is staged.
  const receipt = state.primaryDocument;
  const rows = [];
  if (signed) {
    const supporting = signed.roles.includes("support");
    rows.push(documentRow({ target: "filed", label: supporting ? "Voucher and receipt" : "Voucher",
      document: signed, extra: supporting || receipt ? "" : cashVoucherReceipt.action(signed.document_id) }));
  }
  rows.push(documentRow({ target: "primary", document: receipt, label: "Receipt", noun: "receipt" }));
  els.detail.innerHTML = `${documentList(rows)}
    ${receipt ? `<div class="row-actions"><button type="button" class="btn primary" id="file-receipt">${t("File receipt")}</button></div>` : ""}
    <nav class="drawer-record-tools" aria-label="${t("Transaction actions")}">
      <a class="btn ghost" href="${esc(item.url)}">${t("Open in ledger")}</a>
    </nav>`;
  wireDocumentSlots(els.detail);
  const button = els.detail.querySelector("[data-use-as-receipt], #file-receipt");
  button?.addEventListener("click", async () => {
    if (!(await leaveDocumentEntry()) || !button.isConnected) return;
    button.disabled = true;
    try {
      if (receipt) await fileLateReceipt(item, receipt);
      else if (!await cashVoucherReceipt.file(button, item.voucher_id, detail.voucher.version)) return;
      if (state.detail !== detail) {
        window.cashRefreshNavCounts?.();
        await loadWorklist();
        return;
      }
      await afterCommit(t(receipt ? "Receipt filed for {id}." : "{id} also filed as a receipt.", { id: item.id }), false);
    } catch (error) {
      button.disabled = false;
      showMessage(cashI18n.error(error), "danger");
    }
  });
}

/* ---- exchange ------------------------------------------------------------- */

function renderExchange() {
  const transaction = state.detail.transaction;
  const kind = state.selectedItem.kind;
  const withdrawal = kind === "withdrawal";
  const count = kind === "count";
  const difference = [["USD", transaction.usd], ["MXN", transaction.mxn]]
    .filter(([, amount]) => Number(amount)).map(([currency, amount]) => `${currency} ${cashMoney(amount)}`);
  const movement = count
    ? t("Safe counted on {date}: {result}.", { date: transaction.date,
      result: difference.length ? t("difference {amount}", { amount: difference.join(" · ") }) : t("matched the records") })
    : t(withdrawal ? "USD {usd} withdrawn from the bank on {date}."
      : "USD {usd} exchanged for MXN {mxn} from {account} on {date}.",
    { usd: cashMoney(transaction.usd), mxn: cashMoney(-Number(transaction.mxn)), account: transaction.from_account, date: transaction.date });
  els.detail.innerHTML = `<nav class="drawer-record-tools" aria-label="${t("Transaction actions")}">
      <a class="btn ghost" href="/ledger?txn=${transaction.txn_id}">${t("Open in ledger")}</a>
      ${count ? `<a class="btn ghost" href="${esc(transaction.print_url)}" target="_blank" rel="noopener">${t("Print count sheet")}</a>` : ""}
    </nav><form id="exchange-review-form">
      ${documentList([documentRow({ target: "primary", document: state.primaryDocument,
        label: count ? "Signed count sheet" : withdrawal ? "Withdrawal receipt" : "Exchange receipt",
        noun: count ? "count sheet" : withdrawal ? "withdrawal receipt" : "exchange receipt" })])}
      <div class="record-summary">
        <p>${esc(movement)}</p>
      </div>
      <div class="row-actions"><output class="form-status" role="alert"></output>
        <button type="submit" class="btn primary">${esc(t("Complete & next"))}</button>
      </div>
    </form>`;
  wireDocumentSlots(els.detail);
  const form = document.getElementById("exchange-review-form");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const status = form.querySelector(".form-status");
    if (!state.primaryDocument || !state.inbox.some(item =>
        item.document_id === state.primaryDocument.document_id)) {
      status.textContent = t(count ? "Attach the signed count sheet before saving."
        : `Attach the ${kind} receipt before saving.`);
      return;
    }
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await cashCommand(`/api/review/${kind}/${transaction.txn_id}/complete`, {
        expected_version: transaction.version, document_id: state.primaryDocument.document_id });
      await afterCommit(t(count ? "Count sheet Txn-{id} filed." : withdrawal
        ? "Withdrawal {id} receipt attached." : "Exchange {id} receipt attached.", { id: transaction.txn_id }), true);
    } catch (error) {
      status.textContent = cashI18n.error(error);
    } finally {
      button.disabled = false;
    }
  });
}

/* ---- signout -------------------------------------------------------------- */

function renderSignout() {
  const voucher = state.detail.voucher;
  const filing = state.primaryDocument;
  if (state.purposeDraft === null) state.purposeDraft = voucher.purpose;
  const locked = Boolean(voucher.purpose_locked);
  els.detail.innerHTML = `<nav class="drawer-record-tools" aria-label="${t("Transaction actions")}">
      <button type="button" class="btn ghost" id="print-signout-voucher">${t("Print voucher")}</button>
      <a class="btn ghost" href="/${esc(voucher.voucher_id)}">${t("Open expense report")}</a>
    </nav>
    <form id="signout-purpose-form" class="review-form">
    <section class="sheet-editor-section">
      <div class="form-grid two">
        <label class="full"><span>${t("Purpose")}</span>
          <input name="purpose" maxlength="100" value="${esc(state.purposeDraft)}"
            ${locked ? "readonly" : "required"}></label>
      </div>
    </section>
    ${locked ? "" : `<div class="row-actions"><output class="form-status" role="alert"></output>
      <button type="submit" class="btn ghost">${t("Save purpose")}</button></div>`}
    </form>
    ${documentList([documentRow({ target: "primary", label: "Signed voucher", noun: "voucher",
      document: filing, removeClass: "cancel-filing" })])}
    <div class="row-actions"><output class="form-status" role="alert"></output>
      ${filing ? `<button type="button" class="btn primary" id="file-voucher">${t("File voucher")}</button>` : ""}
    </div>`;
  const purposeForm = document.getElementById("signout-purpose-form");
  const purposeStatus = purposeForm.querySelector(".form-status");
  const savePurpose = async () => {
    if (locked) return true;
    const input = purposeForm.elements.purpose;
    if (input.value === voucher.purpose) {
      state.purposeDirty = false;
      return true;
    }
    const button = purposeForm.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    if (purposeStatus) purposeStatus.textContent = t("Saving…");
    try {
      const saved = await cashCommand(
        `/api/vouchers/${encodeURIComponent(voucher.voucher_id)}/purpose`,
        { expected_version: voucher.version, purpose: input.value },
        { method: "PATCH" });
      voucher.version = saved.version;
      voucher.purpose = saved.purpose;
      state.purposeDraft = saved.purpose;
      state.purposeDirty = false;
      await loadWorklist();
      renderSignout();
      showMessage(t("Purpose saved."));
      return true;
    } catch (error) {
      if (purposeStatus) purposeStatus.textContent = cashI18n.error(error);
      showMessage(cashI18n.error(error), "danger");
      return false;
    } finally {
      if (button) button.disabled = false;
    }
  };
  if (!locked) {
    purposeForm.elements.purpose.addEventListener("input", event => {
      state.purposeDraft = event.target.value;
      state.purposeDirty = true;
    });
  }
  purposeForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!locked) await savePurpose();
  });
  wirePrintVoucher("print-signout-voucher", voucher, () => state.purposeDirty, savePurpose);
  if (filing) {
    document.getElementById("file-voucher")
      .addEventListener("click", async event => {
        event.target.disabled = true;
        try {
          if (state.purposeDirty && !(await savePurpose())) return;
          await cashCommand(`/api/review/signout/${voucher.voucher_id}/attach-voucher`, {
            expected_version: voucher.version, document_id: filing.document_id });
          await afterCommit(t("{id} voucher filed.", { id: voucher.voucher_id }), true);
        } catch (error) {
          showMessage(cashI18n.error(error), "danger");
        } finally { event.target.disabled = false; }
      });
    els.detail.querySelector(".cancel-filing").addEventListener("click", () => {
      const removed = filing;
      state.primaryDocument = null;
      state.dirty = false;
      renderSignout();
      showUndo(t("{name} removed.", { name: documentName(removed) }), () => {
        state.primaryDocument = removed;
        markDirty();
        renderSignout();
      });
    });
  }
  wireDocumentSlots(els.detail);
}

/* ---- addendum -------------------------------------------------------------- */

function renderAddendum() {
  const addendum = state.detail.addendum;
  els.detail.innerHTML = `<nav class="drawer-record-tools" aria-label="${t("Transaction actions")}">
      <a class="btn ghost" href="/voucher/${esc(addendum.voucher_id)}/addendum/${esc(addendum.addendum_id)}/print" target="_blank" rel="noopener">${t("Print addendum")}</a>
    </nav>${documentList([documentRow({ target: "primary", label: "Signed addendum", noun: "addendum",
      document: state.primaryDocument })])}
    <div class="row-actions"><output class="form-status" role="alert"></output>
      ${state.primaryDocument ? `<button type="button" class="btn primary" id="file-addendum">${t("File addendum")}</button>` : ""}
    </div>`;
  wireDocumentSlots(els.detail);
  document.getElementById("file-addendum")?.addEventListener("click", async event => {
    event.target.disabled = true;
    try { await fileAddendum(state.primaryDocument); }
    finally { event.target.disabled = false; }
  });
}

async function fileAddendum(document) {
  const addendum = state.detail.addendum;
  const addendumId = addendum.addendum_id;
  try {
    await cashCommand(`/api/review/addendum/${addendumId}/complete`, {
      expected_version: addendum.version, document_id: document.document_id });
    await afterCommit(t("{id} filed.", { id: addendumId }), true);
  } catch (error) { showMessage(cashI18n.error(error), "danger"); }
}

/* ---- shell ------------------------------------------------------------------ */

function blockProcessingCommits() {
  if (documentsProcessing()) {
    els.detail.querySelectorAll('button[type="submit"], #file-voucher, #file-addendum, #file-receipt').forEach(button => {
      button.disabled = true;
      button.title = t("Wait for document processing to finish");
    });
  }
}

function renderDetail() {
  if (!state.selectedItem || !state.detail) return;
  const openedMenus = openAttachMenus();
  switch (state.selectedItem.kind) {
    case "direct_expense": renderDirectExpense(); break;
    case "late_receipt": renderLateReceipt(); break;
    case "exchange":
    case "withdrawal":
    case "count": renderExchange(); break;
    case "signout": renderSignout(); break;
    case "addendum": renderAddendum(); break;
    default:
      els.detail.innerHTML = `<div class="empty-state"><strong>${t("Unsupported review item")}</strong></div>`;
  }
  reopenAttachMenus(openedMenus);
  blockProcessingCommits();
}

async function afterCommit(text, advance) {
  // Complete & next skips finished payments waiting only on a late receipt.
  // Otherwise it could immediately reopen the payment just completed.
  const oldVisible = currentFilteredItems().filter(item => !item.url);
  const oldIndex = oldVisible.findIndex(item => keyFor(item) === state.selectedKey);
  clearSelection();
  syncUrl();
  setWorkspaceOpen(false);
  renderDocumentRail();
  await Promise.all([loadWorklist(), loadInbox(), loadOptions()]);
  window.cashRefreshNavCounts?.();
  showMessage(text);
  const next = currentFilteredItems().filter(item => !item.url);
  if (advance && next.length) {
    await selectItem(next[Math.min(Math.max(oldIndex, 0), next.length - 1)],
                     { force: true });
  } else els.detail.replaceChildren();
}

const queue = createReviewQueue({ state, els, selectItem, compactReviewLayout });
const { loadWorklist, renderWorklist, keyFor, currentFilteredItems, setMode,
  setWorkspaceOpen, selectAdjacentRecord } = queue;
const { renderDocumentRail, updateInboxCount } = createReviewViewer({
  state, els, queue, documentName, isStagedHere, pageCount, showMessage,
  leaveDocumentEntry, openDocument, pickDocument, deleteInboxDocument, confirmDocumentAttachment,
  attachDocumentToTransaction, addSignoutReceipt, loadInbox,
});
const { renderDirectExpense, captureDirectRows, saveReceiptChanges,
  waitForDirectSave, syncDirectSaveControls } = createReviewPayment({
  state, els, queue, markDirty, showMessage, wirePrintVoucher, documentName, loadInbox,
  afterCommit, documentsProcessing,
  slots: { documentRow, documentList, addReceiptRow, emptyRow, wireDocumentSlots },
});

/* ---- events ----------------------------------------------------------------- */

els.browse.addEventListener("click", () => afterLeavingDocumentEntry(() => {
  state.uploadIntent = state.documentPickTarget || "inbox";
  els.picker.value = "";
  els.picker.click();
}));
els.picker.addEventListener("cancel", () => { state.uploadIntent = null; });
els.picker.addEventListener("change", async () => {
  const file = els.picker.files[0];
  const intent = state.uploadIntent;
  state.uploadIntent = null;
  els.picker.value = "";
  if (!file || !intent) return;
  if (intent === "inbox") {
    await uploadToRail(file);
  } else {
    await uploadForSlot(file, intent);
  }
  if (intent !== "inbox") closeDocumentRail();
});
els.drop.addEventListener("dragover", event => {
  event.preventDefault(); els.drop.classList.add("dragging");
});
els.drop.addEventListener("dragleave", () => els.drop.classList.remove("dragging"));
els.drop.addEventListener("drop", async event => {
  event.preventDefault(); els.drop.classList.remove("dragging");
  const file = event.dataTransfer.files[0];
  if (!file || !(await leaveDocumentEntry())) return;
  if (state.documentPickTarget) {
    await uploadForSlot(file, state.documentPickTarget);
    closeDocumentRail();
  } else await uploadToRail(file);
});
els.cancelPick.addEventListener("click", () => {
  state.documentPickTarget = null;
  updateEvidenceHeading();
  closeDocumentRail();
});
els.openDocuments.addEventListener("click", () => openDocumentRail());
els.drawerDocuments.addEventListener("click", () => openDocumentRail());
els.closeDocuments.addEventListener("click", closeDocumentRail);
els.tabs.forEach(tab => tab.addEventListener("click", async () => {
  await waitForDirectSave();
  if ((state.dirty || state.purposeDirty) && !(await confirmDiscardChanges())) return;
  if (!(await leaveDocumentEntry())) return;
  clearSelection();
  setMode(tab.dataset.reviewMode);
  closeDocumentRail();
  syncUrl();
  renderWorklist();
  renderDocumentRail();
}));

document.addEventListener("keydown", event => {
  if (event.defaultPrevented || document.querySelector("dialog[open]")) return;
  const railOpen = els.evidencePane.classList.contains("mobile-open");
  if (event.key === "Escape" && railOpen) {
    closeDocumentRail();
    event.preventDefault();
    return;
  }
  if (event.key === "Escape" && state.selectedItem &&
      !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    selectItem(state.selectedItem);
    event.preventDefault();
    return;
  }
  const target = event.target instanceof Element ? event.target : document.activeElement;
  const typing = target?.closest("input, textarea, select, [contenteditable]:not([contenteditable='false']), [role='textbox'], [role='combobox'], [role='dialog']");
  const modified = event.ctrlKey || event.metaKey || event.altKey;
  if (event.key.toLowerCase() === "f" && !modified && !typing) {
    if (railOpen) closeDocumentRail();
    els.filter.focus();
    event.preventDefault();
    return;
  }
  if (railOpen || typing || modified || !["j", "k"].includes(event.key.toLowerCase())) return;
  selectAdjacentRecord(event.key.toLowerCase() === "j" ? 1 : -1);
  event.preventDefault();
});
window.addEventListener("beforeunload", event => {
  if (!state.dirty && !state.purposeDirty && !state.documentActionDirty) return;
  event.preventDefault();
  event.returnValue = "";
});
window.matchMedia("(max-width: 1200px)")
  .addEventListener("change", syncResponsivePanes);

async function bootstrap() {
  try {
    await Promise.all([loadOptions(), loadWorklist(), loadInbox()]);
    const params = new URLSearchParams(location.search);
    const reports = params.get("tab") === "reports" || (!params.has("document") && !params.has("item")
        && state.items.length && state.items.every(item => item.kind === "expense_report"));
    setMode(reports ? "submissions" : "transactions");
    updateEvidenceHeading();
    renderWorklist();
    const requested = params.get("item");
    const requestedItem = requested
      ? state.items.find(item => keyFor(item) === requested) : null;
    if (requestedItem) await selectItem(requestedItem, { force: true });
    const requestedDocument = params.get("document");
    if (requestedDocument) {
      state.activeDocument = state.inbox.find(item => item.document_id === requestedDocument) || null;
      renderDocumentRail();
      if (state.activeDocument) openDocumentRail();
    }
    syncResponsivePanes();
  } catch (error) {
    showMessage(cashI18n.error(error), "danger");
    els.detail.innerHTML = `<div class="empty-state"><strong>${t("Review could not load")}</strong>
      <span>${esc(cashI18n.error(error))}</span></div>`;
  }
}

document.addEventListener("language-change", () => {
  captureDirectRows();
  setMode(state.mode);
  updateEvidenceHeading();
  renderWorklist();
  renderDocumentRail();
  renderDetail();
});

bootstrap();
cashWatchInbox(loadInbox);
