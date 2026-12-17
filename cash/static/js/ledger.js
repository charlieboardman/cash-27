/* Ledger browser with a transaction drawer for documents, edits, and voiding. */
const tableBody = document.querySelector("#txns tbody");
const drawer = document.getElementById("transaction-drawer");
const drawerBody = document.getElementById("drawer-body");
const scrim = document.getElementById("drawer-scrim");
const searchInput = document.getElementById("ledger-search");
const viewButtons = [...document.querySelectorAll(".ledger-view")];
let currentTransactionId = null;
let activeView = "active";
let currentPage = 1;
let totalPages = 1;
let firstPage = 1;
let loadVersion = 0;
let loading = false;
let failedLoad = null;
const startSentinel = document.getElementById("ledger-start");
const endSentinel = document.getElementById("ledger-end");
const retryButton = document.getElementById("retry-ledger");
const esc = cashEsc;
const api = cashApi;


const typeLabel = cashLabels.type;
const documentRoles = { voucher: "Voucher", support: "Receipt" };

const historyLabels = {
  date: "Date", same_day_seq: "Order on this date", from_account: "From account",
  to_account: "To account", usd_cents: "USD amount", mxn_centavos: "MXN amount",
  class_code: "Class code", receipt_face_usd_cents: "Receipt amount (USD)",
  receipt_face_mxn_centavos: "Receipt amount (MXN)", assigned_rate_milli: "Exchange rate",
  recipient: "Recipient", vendor: "Vendor", description: "Description",
  project: "Project", notes: "Notes", posting_state: "Status", void_reason: "Void reason",
};
function historyValue(field, value) {
  if (value == null || value === "") return "—";
  if (field.endsWith("_cents") || field.endsWith("_centavos")) return esc((value / 100).toFixed(2));
  if (field === "assigned_rate_milli") return esc((value / 1000).toFixed(3));
  if (field === "posting_state") {
    const label = cashLabels.status(value);
    return `<span data-i18n="${esc(label)}">${esc(cashI18n.t(label))}</span>`;
  }
  return esc(value);
}
function historyChanges(edit, type) {
  return `<dl class="edit-changes">${edit.changes.map(change => {
    const label = type === "signout" && change.field === "description"
      ? "Purpose" : historyLabels[change.field] || change.field;
    return `<div><dt data-i18n="${esc(label)}">${esc(cashI18n.t(label))}</dt>
      <dd><span>${historyValue(change.field, change.before)}</span> → <span>${historyValue(change.field, change.after)}</span></dd></div>`;
  }).join("")}</dl>`;
}

function transactionStatus(transaction) {
  if (transaction.posting_state !== "active") return cashLabels.status(transaction.posting_state);
  if (transaction.missing_receipt) return "Missing receipt";
  return transaction.incomplete ? "Incomplete" : "";
}

async function load(params = "", mode = "replace") {
  if (mode !== "replace" && loading) return;
  const version = ++loadVersion;
  loading = true;
  retryButton.hidden = true;
  observer.disconnect();
  try {
    const data = await api("/api/ledger" + params);
    if (version !== loadVersion) return;
    const anchor = tableBody.firstElementChild;
    const anchorTop = anchor?.getBoundingClientRect().top;
    const fragment = document.createDocumentFragment();

    document.getElementById("starting-balance-callout").hidden = data.has_opening;
    fillFilterChoices(data.filters);
    // Selects fill after the first load; restore a value that arrived in the URL.
    for (const name of ["fy", "account", "class"]) {
      const wanted = new URLSearchParams(window.location.search).get(name);
      if (wanted && !filterForm.elements[name].value) filterForm.elements[name].value = wanted;
    }
    if (mode === "replace") tableBody.innerHTML = "";
    for (const transaction of data.transactions) {
      const row = document.createElement("tr");
      row.className = transaction.posting_state === "active"
        ? "" : transaction.posting_state;
      row.tabIndex = 0;
      row.dataset.txn = transaction.txn_id;
      const stateLabel = transactionStatus(transaction);
      const stateClass = transaction.incomplete && transaction.posting_state === "active"
        ? " warning" : "";
      const calculatedUsd = transaction.txn_type === "expense" &&
        transaction.calc_usd != null
        ? cashMoney(transaction.calc_usd) : "—";
      row.innerHTML = `<td class="txn-id">#${transaction.txn_id}</td>
        <td>${esc(transaction.date)}</td><td data-i18n>${esc(typeLabel(transaction.txn_type))}</td>
        <td class="ledger-vendor">${esc(transaction.vendor || (transaction.txn_type === "expense" && transaction.to_account === "UNALLOCATED_EXPENSE" ? transaction.recipient : "") || "—")}</td>
        <td><span class="movement-route">${esc(transaction.from_account)} <b>→</b> ${esc(transaction.to_account)}</span>
          ${transaction.description ? `<small>${esc(transaction.description)}</small>` : ""}</td>
        <td class="num">${cashMoney(transaction.usd)}</td>
        <td class="num">${cashMoney(transaction.mxn)}</td>
        <td class="num">${calculatedUsd}</td>
        <td>${esc(transaction.addendum_id || transaction.voucher_id || "—")}</td>
        <td>${stateLabel ? `<span class="status-pill${stateClass}" data-i18n>${esc(stateLabel)}</span>` : ""}</td>`;
      row.addEventListener("click", () => openTransaction(transaction.txn_id));
      row.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") {
          openTransaction(transaction.txn_id); event.preventDefault();
        }
      });
      fragment.appendChild(row);
    }
    cashI18n.apply(fragment);
    if (mode === "prepend") tableBody.prepend(fragment);
    else tableBody.append(fragment);
    if (mode === "prepend" && anchor) {
      window.scrollBy(0, anchor.getBoundingClientRect().top - anchorTop);
    }
    document.getElementById("ledger-empty").hidden = tableBody.children.length !== 0;
    if (mode !== "append") firstPage = data.page;
    if (mode !== "prepend") currentPage = data.page;
    totalPages = data.pages;
    const first = data.total ? (firstPage - 1) * data.per_page + 1 : 0;
    const last = Math.min(currentPage * data.per_page, data.total);
    const summary = document.getElementById("ledger-summary");
    Object.assign(summary.dataset, { i18n: "Showing {first}–{last} of {total}", first, last, total: data.total });
    summary.textContent = cashI18n.t(summary.dataset.i18n, summary.dataset);
    if (mode === "replace" && new URLSearchParams(params).get("page") === "last") {
      tableBody.lastElementChild?.scrollIntoView({ block: "end" });
    }
    failedLoad = null;
  } catch (error) {
    if (version !== loadVersion) return;
    failedLoad = () => load(params, mode);
    retryButton.hidden = false;
    console.error(error);
  } finally {
    if (version === loadVersion) {
      loading = false;
      if (!failedLoad) {
        if (firstPage > 1) observer.observe(startSentinel);
        if (currentPage < totalPages) observer.observe(endSentinel);
      }
    }
  }
}

const observer = new IntersectionObserver(entries => {
  if (loading || failedLoad) return;
  const end = entries.find(entry => entry.target === endSentinel && entry.isIntersecting);
  const start = entries.find(entry => entry.target === startSentinel && entry.isIntersecting);
  const mode = end && currentPage < totalPages ? "append"
    : start && firstPage > 1 ? "prepend" : null;
  if (!mode) return;
  const params = new URLSearchParams(currentFilterQuery());
  params.set("page", String(mode === "append" ? currentPage + 1 : firstPage - 1));
  load(`?${params}`, mode);
}, { rootMargin: "150px" });
retryButton.addEventListener("click", () => failedLoad?.());

function optionRows(rows, valueKey, labelKey, selected) {
  return rows.map(row => `<option value="${esc(row[valueKey])}"
    ${row[valueKey] === selected ? "selected" : ""}>${esc(row[labelKey])} · ${esc(row[valueKey])}</option>`).join("");
}

// Focus goes into the drawer when it opens, stays inside while it is open,
// and returns to the row that opened it.
let drawerOpener = null;
let drawerScrollPosition = 0;
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), ' +
  'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

async function openTransaction(txnId) {
  if (drawer.hidden) {
    drawerOpener = document.activeElement;
    drawerScrollPosition = window.scrollY;
  }
  currentTransactionId = txnId;
  const url = new URL(window.location.href);
  url.searchParams.set("txn", String(txnId));
  window.history.replaceState(window.history.state, "", url);
  drawer.hidden = false;
  scrim.hidden = false;
  drawer.focus();
  drawerBody.innerHTML = `<div class="loading-state">${cashI18n.t("Loading transaction…")}</div>`;
  try {
    const data = await api(`/api/ledger/${txnId}`);
    const t = data.transaction;
    // A completed direct expense can take a receipt that arrived later.
    data.inbox = t.posting_state === "active" && (!t.incomplete || t.missing_receipt) && t.txn_type === "expense" &&
      t.from_account === "SAFE" && t.voucher_id
      ? cashReadyDocuments(await cashInbox())
      : null;
    if (currentTransactionId === txnId) renderDrawer(data);
  } catch (error) {
    if (currentTransactionId === txnId)
      drawerBody.innerHTML = `<div class="empty-state"><strong>${cashI18n.t("Unable to load")}</strong><span>${esc(cashI18n.error(error))}</span></div>`;
  }
}

// The fields each kind of transaction can change (history.EDITABLE_BY_TYPE).
const EDIT_FIELDS = {
  expense: ["date", "to_account", "class_code", "usd", "mxn", "receipt_face", "vendor", "project", "description", "notes"],
  signout: ["recipient", "date", "usd", "mxn", "description", "notes"],
  addendum: ["date", "usd", "mxn", "description", "notes"],
  exchange: ["date", "from_account", "usd", "mxn", "notes"],
  bank_withdrawal: ["date", "usd", "notes"],
  opening: ["date", "usd", "mxn", "assigned_rate", "notes"],
  donation: ["date", "usd", "mxn", "assigned_rate", "notes"],
  adjustment: ["date", "from_account", "to_account", "usd", "mxn", "assigned_rate", "description", "notes"],
};

function editFields(transaction, data, classOptions, requiresClass) {
  const type = transaction.txn_type;
  const accounts = kinds => data.accounts.filter(account => !kinds || kinds.includes(account.kind));
  const input = (name, label, value, attributes = "") =>
    `<label><span data-i18n>${label}</span><input name="${name}" value="${esc(value ?? "")}" ${attributes}></label>`;
  const money = { inputmode: 'inputmode="decimal"' };
  const usd = Number(transaction.usd), mxn = Number(transaction.mxn);
  const mixed = (usd > 0 && mxn < 0) || (mxn > 0 && usd < 0);
  const fields = {
    date: `<label><span data-i18n>Date</span><input type="date" name="date" value="${esc(transaction.date)}" required></label>`,
    to_account: type === "expense"
      ? `<label><span data-i18n>Account code</span><select name="to_account">${optionRows(accounts(["expense"]), "account_id", "name", transaction.to_account)}</select></label>`
      : `<label><span data-i18n>Cash moved to</span><select name="to_account">${optionRows(accounts(), "account_id", "name", transaction.to_account)}</select></label>`,
    from_account: type === "exchange"
      ? `<label><span data-i18n>Cash account</span><select name="from_account">${optionRows(accounts(["safe", "signout"]), "account_id", "name", transaction.from_account)}</select></label>`
      : `<label><span data-i18n>Cash moved from</span><select name="from_account">${optionRows(accounts(), "account_id", "name", transaction.from_account)}</select></label>`,
    class_code: `<label><span data-i18n>Class code</span><select name="class_code" ${requiresClass ? "required" : ""}>${classOptions}</select></label>`,
    usd: input("usd", "USD", transaction.usd, money.inputmode),
    mxn: input("mxn", "MXN", transaction.mxn, money.inputmode),
    // Only receipts paid in one currency with change in the other carry a total.
    receipt_face: mixed || transaction.receipt_face_usd || transaction.receipt_face_mxn
      ? input("receipt_face_usd", "Receipt total (USD)", transaction.receipt_face_usd, money.inputmode) +
        input("receipt_face_mxn", "Receipt total (MXN)", transaction.receipt_face_mxn, money.inputmode) : "",
    assigned_rate: mxn || transaction.assigned_rate
      ? input("assigned_rate", "MXN per USD rate", transaction.assigned_rate, money.inputmode) : "",
    recipient: `<label><span data-i18n="Recipient">${esc(cashI18n.t("Recipient"))}</span>
      <input name="recipient" value="${esc(transaction.recipient || "")}" maxlength="60" ${transaction.recipient ? "required" : ""}></label>`,
    vendor: input("vendor", "Vendor", transaction.vendor),
    project: input("project", "Project", transaction.project),
    description: `<label class="full"><span data-i18n>${type === "signout" ? "Purpose" : "Description"}</span><input name="description" value="${esc(transaction.description)}" ${type === "signout" ? `maxlength="100" required ${transaction.purpose_locked ? "readonly" : ""}` : ""}></label>`,
    notes: `<label class="full"><span data-i18n>Notes</span><input name="notes" value="${esc(transaction.notes)}"></label>`,
  };
  const editable = transaction.payment_locked ? ["date"] : transaction.to_account === "UNALLOCATED_EXPENSE"
    ? ["date", "usd", "mxn"] : EDIT_FIELDS[type] || ["date", "description", "notes"];
  return editable.map(name => fields[name]).join("");
}

function documentCard(transaction, doc) {
  const voucher = doc.doc_type === "voucher" && doc.roles.includes("voucher") &&
    transaction.posting_state === "active";
  const canUseAsReceipt = doc.voucher_version != null && !doc.roles.includes("support");
  const role = doc.doc_type === "statement" ? "No-receipt statement"
    : doc.doc_type === "purchase_log" ? "Purchase log"
    : doc.doc_type === "physical_count" ? "Count sheet"
    : ["voucher", "support"].filter(name => doc.roles.includes(name)).map(name => documentRoles[name]).join(" and ");
  return `<div class="scan-document"><a class="document-link" href="${esc(doc.stream_url)}" data-document-id="${esc(doc.document_id)}">
    <span class="pdf-mark">PDF</span><span><strong>${esc(doc.reference)}</strong>
     <small><span data-i18n>${esc(role)}</span> · <span data-count="${esc(doc.page_count || "?")}" data-i18n="{count} ${doc.page_count === 1 ? "page" : "pages"}"></span></small></span></a>
    ${voucher ? cashReplaceScan.menu(doc.document_id) : ""}</div>
    ${canUseAsReceipt ? cashVoucherReceipt.action(doc.document_id) : ""}`;
}

function renderDrawer(data) {
  const transaction = data.transaction;
  const title = document.getElementById("drawer-title");
  Object.assign(title.dataset, { i18n: "Transaction #{id}", id: transaction.txn_id });
  title.textContent = cashI18n.t(title.dataset.i18n, title.dataset);
  const requiresClass = transaction.posting_state === "active" &&
    transaction.txn_type === "expense" &&
    transaction.to_account !== "UNALLOCATED_EXPENSE";
  const classOptions = `<option value="" data-i18n>${requiresClass ? "Choose class code" : "No class"}</option>` +
    optionRows(data.classes, "class_code", "name", transaction.class_code);
  const documentsById = new Map();
  for (const document of data.documents) {
    // One PDF can serve both roles; list it once, named as the voucher.
    const seen = documentsById.get(document.document_id);
    const roles = [...(seen?.roles || []), document.role];
    documentsById.set(document.document_id,
      { ...(seen && document.role !== "voucher" ? seen : document), roles });
  }
  const documents = () => documentsById.size ? [...documentsById.values()].map(doc =>
    documentCard(transaction, doc)).join("") :
    `<p class="muted" data-i18n>No documents attached.</p>`;
  drawerBody.onclick = async event => {
    const use = event.target.closest("[data-use-as-receipt]");
    if (use) {
      const doc = documentsById.get(use.dataset.useAsReceipt);
      if (!await cashVoucherReceipt.file(use, transaction.voucher_id, doc.voucher_version)) return;
      // Refresh only the documents so an unfinished Ledger edit stays intact.
      if (use.isConnected && currentTransactionId === transaction.txn_id) {
        doc.roles.push("support");
        const list = use.closest(".drawer-documents");
        list.innerHTML = documents();
        cashI18n.apply(list);
        if (transaction.missing_receipt) drawerBody.querySelector("[data-transaction-status]")?.remove();
        list.querySelector(`[data-document-id="${CSS.escape(doc.document_id)}"]`).focus({ preventScroll: true });
      }
      window.cashRefreshNavCounts?.();
      await load(currentFilterQuery());
      return;
    }
    const replace = event.target.closest('[data-replace-scan]');
    if (replace) {
      replace.closest('details').open = false;
      if (await cashReplaceScan.open(transaction.voucher_id, documentsById.get(replace.dataset.replaceScan))) {
        await openTransaction(transaction.txn_id);
        window.cashRefreshNavCounts?.();
      }
      return;
    }
    const link = event.target.closest("[data-document-id]");
    if (!link) return;
    event.preventDefault();
    const doc = documentsById.get(link.dataset.documentId);
    const dialog = document.getElementById("transaction-document");
    const pages = document.getElementById("transaction-document-pages");
    document.getElementById("transaction-document-title").textContent = doc.reference;
    pages.innerHTML = cashPageViewer.markup();
    dialog.showModal();
    cashPageViewer.mount(pages, doc);
    document.getElementById("close-document").onclick = () => dialog.close();
    dialog.onclose = () => { pages.replaceChildren(); link.focus(); };
  };
  const edits = data.edits.length ? `<ol class="edit-history">${data.edits.map(edit =>
    `<li><time>${esc(edit.created_at.replace("T", " ").slice(0, 19))}</time>
      ${edit.reason ? `<span>${esc(edit.reason)}</span>` : ""}${historyChanges(edit, transaction.txn_type)}</li>`).join("")}</ol>` :
    `<p class="muted" data-i18n="No edits">${esc(cashI18n.t("No edits"))}</p>`;
  const stateLabel = transactionStatus(transaction);
  const stateFact = stateLabel
    ? `<div class="fact" data-transaction-status><span data-i18n>Status</span><strong data-i18n>${esc(stateLabel)}</strong></div>`
    : "";
  const openingWarning = transaction.txn_type === "opening"
    ? `<p class="notice warning" data-i18n>Changing starting cash recalculates every
       later transaction, so reports already sent will no longer match.</p>`
    : "";
  const signoutWorkspace = transaction.voucher_type === "signout" &&
    ["signout", "addendum"].includes(transaction.txn_type)
    ? `<a class="btn ghost" href="/${esc(transaction.voucher_id)}" data-i18n>Open expense report</a>` : "";
  const transactionWorkspace = transaction.incomplete && !transaction.missing_receipt
    && !transaction.count_id && !["bank_withdrawal", "exchange"].includes(transaction.txn_type)
    ? `<a class="btn primary" href="/transactions/${transaction.txn_id}" data-i18n>Finish this transaction</a>` : "";
  const addendumPrint = transaction.voucher_id && transaction.addendum_id
    ? `<a class="btn ghost" href="/voucher/${esc(transaction.voucher_id)}/addendum/${esc(transaction.addendum_id)}/print" target="_blank" rel="noopener" data-i18n>Print addendum</a>` : "";
  const directPayment = transaction.txn_type === "expense" &&
    transaction.from_account === "SAFE" && transaction.voucher_type === "direct_expense";
  const directAddendumPayment = directPayment && Boolean(transaction.addendum_id);
  const addAddendum = transaction.direct_addendum
    ? `<button class="btn primary" type="button" id="add-direct-addendum" data-i18n>Add addendum</button>` : "";
  const refundSources = transaction.direct_addendum?.refund_sources || [];
  const directAddendumMarkup = transaction.direct_addendum ? `<section class="drawer-section" id="direct-addendum-section" hidden>
      <h3 data-i18n>Add addendum</h3>
      <p class="muted" data-i18n>Uses the original payment's account, class, project, and description.</p>
      <form id="direct-addendum-form" data-new-direct-addendum>
        <div class="form-grid two">
          <label><span data-i18n>Type</span><select name="kind">
            <option value="positive" data-i18n>Additional payment</option>
            <option value="return" data-i18n>Vendor refund</option>
          </select></label>
          <label id="direct-refund-source" hidden><span data-i18n>Payment being refunded</span>
            <select name="source_txn_id">${refundSources.map(source => `<option value="${source.txn_id}">${esc(source.reference)} · ${esc(source.date)} · USD ${cashMoney(source.usd)} · MXN ${cashMoney(source.mxn)}</option>`).join("")}</select></label>
          <label><span data-i18n>Date</span><input name="date" type="date" value="${cashToday()}" required></label>
          <label><span data-i18n>Reason</span><input name="reason" maxlength="200"></label>
          <label><span>USD</span><input name="usd" inputmode="decimal" min="0"></label>
          <label><span>MXN</span><input name="mxn" inputmode="decimal" min="0"></label>
          <label><span data-i18n>Approver name</span><input name="approver_name" maxlength="60" value="${esc(transaction.direct_addendum.approver_name)}" readonly></label>
        </div>
        <output class="drawer-status" role="alert"></output>
        <div class="workflow-action-buttons">
          <button type="submit" class="btn primary" value="save" data-i18n>Save</button>
          <button type="submit" class="btn" value="print" data-i18n>Save and print addendum</button>
        </div>
      </form>
    </section>` : "";
  const addReceipt = !data.inbox ? "" : data.inbox.length
    ? `<form id="add-receipt-form" class="add-receipt-form">
        <label><span data-i18n>Add receipt</span><select name="document_id" required>
          <option value="" data-i18n>Choose from inbox</option>
          ${data.inbox.map(doc => `<option value="${esc(doc.document_id)}">${esc(doc.display_name || doc.document_id)}</option>`).join("")}
        </select></label>
        <output class="drawer-status" role="alert"></output>
        <button class="btn" data-i18n>Add receipt</button></form>`
    : `<a class="btn ghost" href="/capture" data-i18n>Capture receipt</a>`;
  const attachReceipt = transaction.incomplete &&
    ["bank_withdrawal", "exchange"].includes(transaction.txn_type)
    ? `<a class="btn primary" href="/review?item=${transaction.txn_type === "exchange" ? "exchange" : "withdrawal"}:${transaction.txn_id}" data-i18n>Attach receipt</a>`
    : transaction.count_id ? `<a class="btn ghost" href="/balances/count/${transaction.count_id}/print"
        target="_blank" rel="noopener" data-i18n>Print count sheet</a>${transaction.incomplete
        ? ` <a class="btn primary" href="/review?item=count:${transaction.count_id}" data-i18n>Attach count sheet</a>` : ""}` : "";
  const paperwork = `<section class="drawer-section"><h3 data-i18n>Documents</h3>
    <div class="drawer-documents">${documents()}</div>${attachReceipt}${addReceipt}</section>`;
  drawerBody.innerHTML = `<section class="drawer-summary">
      <div class="fact-grid">
        <div class="fact"><span data-i18n>Type</span><strong data-i18n>${esc(typeLabel(transaction.txn_type))}</strong></div>
        <div class="fact"><span data-i18n>Voucher</span><strong>${esc(transaction.voucher_id || "—")}</strong></div>
        ${stateFact}
      </div>
      <div class="workflow-action-buttons">
        ${signoutWorkspace}
        ${transactionWorkspace}
        ${addendumPrint}
        ${addAddendum}
      </div>
    </section>
    ${directAddendumMarkup}
    ${directPayment ? paperwork : ""}
    <form id="history-edit-form" class="drawer-section">
      <h3 data-i18n>Edit</h3>
      ${openingWarning}
      <div class="form-grid two">${editFields(transaction, data, classOptions, requiresClass)}
        <label class="full"><span data-i18n>Reason for change</span><textarea name="reason" rows="2"></textarea></label>
      </div>
      <details class="ledger-advanced"><summary data-i18n>Order on this date</summary>
        <label><span data-i18n>Position among this day's transactions</span><input type="number" name="same_day_seq" min="0" value="${transaction.same_day_seq}" required>
          <small data-i18n>Change only when this event happened before another one on the same day.</small></label>
      </details>
      <output class="drawer-status" role="alert"></output>
      <button class="btn primary" ${transaction.posting_state !== "active" ? "disabled" : ""} data-i18n>Save changes</button>
    </form>
    ${directPayment ? "" : paperwork}
    <section class="drawer-section"><h3 data-i18n="Edit history">${esc(cashI18n.t("Edit history"))}</h3>${edits}</section>
    ${transaction.posting_state === "active" ? `<form id="void-form" class="drawer-section danger-zone">
      <h3 data-i18n>Void</h3>
      <p data-i18n data-voucher="${esc(transaction.voucher_id)}">${directAddendumPayment
        ? "Voids this addendum only. The original payment and other addenda are unchanged."
        : directPayment
        ? "Voids the whole payment, voucher {voucher}, and all of its addenda. They stay in history but no longer count in balances or reports."
        : "The transaction stays in history but no longer counts in balances or reports."}</p>
      <label><span data-i18n>Reason</span><textarea name="reason" rows="2" required></textarea></label>
      <output class="drawer-status" role="alert"></output>
      <button class="btn danger" data-i18n>${directAddendumPayment ? "Void addendum" : directPayment ? "Void payment" : "Void transaction"}</button></form>` : ""}`;
  cashI18n.apply(drawerBody);

  const directAddendumForm = document.getElementById("direct-addendum-form");
  const directAddendumSection = document.getElementById("direct-addendum-section");
  document.getElementById("add-direct-addendum")?.addEventListener("click", () => {
    directAddendumSection.hidden = false;
    directAddendumForm.elements.kind.focus();
  });
  const updateRefundSource = () => {
    if (!directAddendumForm) return;
    const refund = directAddendumForm.elements.kind.value === "return";
    const label = document.getElementById("direct-refund-source");
    label.hidden = !refund;
    directAddendumForm.elements.source_txn_id.required = refund;
  };
  directAddendumForm?.elements.kind.addEventListener("change", updateRefundSource);
  directAddendumForm?.addEventListener("submit", async event => {
    event.preventDefault();
    const printing = event.submitter?.value === "print";
    const tab = printing ? window.open("about:blank", "_blank") : null;
    const output = directAddendumForm.querySelector("output");
    const buttons = [...directAddendumForm.querySelectorAll("button")];
    const values = Object.fromEntries(new FormData(directAddendumForm));
    values.usd ||= "0";
    values.mxn ||= "0";
    if (values.kind !== "return") delete values.source_txn_id;
    buttons.forEach(button => { button.disabled = true; });
    output.textContent = cashI18n.t("Saving…");
    try {
      const result = await cashCommand("/api/addenda/prepare", {
        voucher_id: transaction.voucher_id, ...values });
      if (tab) {
        tab.opener = null;
        tab.location.replace(result.print_url);
      }
      await load(currentFilterQuery());
      await openTransaction(result.txn_ids[0]);
      window.cashRefreshNavCounts?.();
    } catch (error) {
      if (tab) tab.close();
      output.textContent = cashI18n.error(error);
      buttons.forEach(button => { button.disabled = false; });
    }
  });

  const editForm = document.getElementById("history-edit-form");
  editForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (transaction.txn_type === "opening" && !(await cashConfirm(cashI18n.t("Change the starting cash?"), {
      message: cashI18n.t("Every later transaction is recalculated."),
      confirmLabel: cashI18n.t("Change"), cancelLabel: cashI18n.t("Cancel") }))) return;
    const form = new FormData(editForm);
    const status = editForm.querySelector("output");
    const body = Object.fromEntries(form.entries());
    body.expected_version = transaction.version;
    status.textContent = cashI18n.t("Saving…");
    try {
      await cashCommand(`/api/ledger/${transaction.txn_id}`, body, { method: "PATCH" });
      status.textContent = cashI18n.t("Saved.");
      await load(currentFilterQuery());
      await openTransaction(transaction.txn_id);
    } catch (error) { status.textContent = cashI18n.error(error); }
  });
  document.getElementById("add-receipt-form")?.addEventListener("submit", async event => {
    event.preventDefault();
    const status = event.target.querySelector("output");
    status.textContent = cashI18n.t("Saving…");
    try {
      await cashCommand(`/api/ledger/${transaction.txn_id}/receipts`, {
        document_id: new FormData(event.target).get("document_id") });
      window.cashRefreshNavCounts?.();
      await load(currentFilterQuery());
      await openTransaction(transaction.txn_id);
    } catch (error) { status.textContent = cashI18n.error(error); }
  });
  document.getElementById("void-form")?.addEventListener("submit", async event => {
    event.preventDefault();
    const form = new FormData(event.target);
    const status = event.target.querySelector("output");
    if (!(await cashConfirm(directAddendumPayment ? cashI18n.t("Void addendum {addendum}?", { addendum: transaction.addendum_id })
                                          : directPayment ? cashI18n.t("Void payment {voucher} and all of its addenda?", { voucher: transaction.voucher_id })
                                          : cashI18n.t("Void transaction #{id}?", { id: transaction.txn_id }),
      { message: cashI18n.t("It stays in history but no longer counts in balances or reports."),
        confirmLabel: cashI18n.t("Void"), cancelLabel: cashI18n.t("Cancel"), danger: true }))) return;
    try {
      await cashCommand(`/api/ledger/${transaction.txn_id}/void`, {
        expected_version: transaction.version, reason: form.get("reason") });
      await load(currentFilterQuery());
      await openTransaction(transaction.txn_id);
    } catch (error) { status.textContent = cashI18n.error(error); }
  });
}

function closeDrawer() {
  if (drawer.hidden) return;
  const id = currentTransactionId;
  const scrollPosition = drawerScrollPosition;
  drawer.hidden = true; scrim.hidden = true; currentTransactionId = null;
  const url = new URL(window.location.href);
  url.searchParams.delete("txn");
  window.history.replaceState(window.history.state, "", url);
  const row = drawerOpener?.isConnected ? drawerOpener
    : document.querySelector(`#txns tbody tr[data-txn="${id}"]`);
  row?.focus({ preventScroll: true });
  window.scrollTo(0, scrollPosition);
  drawerOpener = null;
}
document.getElementById("close-drawer").addEventListener("click", closeDrawer);
scrim.addEventListener("click", closeDrawer);
document.addEventListener("keydown", event => {
  if (drawer.hidden || document.getElementById("transaction-document").open) return;
  if (event.key === "Escape" && !document.querySelector("dialog[open]")) closeDrawer();
  if (event.key !== "Tab") return;
  const items = [...drawer.querySelectorAll(FOCUSABLE)].filter(item => item.offsetParent !== null);
  if (!items.length) { event.preventDefault(); drawer.focus(); return; }
  const first = items[0], last = items[items.length - 1];
  if (event.shiftKey && (document.activeElement === first || document.activeElement === drawer)) {
    event.preventDefault(); last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault(); first.focus();
  }
});

const filterForm = document.getElementById("filters");

function currentFilterQuery() {
  const params = new URLSearchParams(window.location.search);
  params.delete("txn");
  const query = params.toString();
  return query ? `?${query}` : "";
}

function loadCurrentState() {
  return load(currentFilterQuery()).catch(error => {
    tableBody.innerHTML = "";
    console.error(error);
  });
}

function syncViewButtons() {
  for (const button of viewButtons) {
    button.setAttribute("aria-pressed", String(button.dataset.view === activeView));
  }
}

function updateLedgerFromControls() {
  if (!drawer.hidden) closeDrawer();
  const url = new URL(window.location.href);
  url.search = "";
  if (activeView !== "active") url.searchParams.set("view", activeView);
  for (const [key, value] of new FormData(filterForm)) {
    if (value) url.searchParams.set(key, value);
  }
  const search = searchInput.value.trim();
  if (search) url.searchParams.set("q", search);
  window.history.replaceState(window.history.state, "", url);
  loadCurrentState();
}

// View, filter, and search changes start over at the first page.
let filterTimer = null;
function applyFilters() {
  window.clearTimeout(filterTimer);
  filterTimer = window.setTimeout(updateLedgerFromControls, 250);
}

function jumpToEnd() {
  window.clearTimeout(filterTimer);
  if (!drawer.hidden) closeDrawer();
  const url = new URL(window.location.href);
  url.searchParams.set("page", "last");
  url.searchParams.delete("txn");
  window.history.replaceState(window.history.state, "", url);
  loadCurrentState();
}

function fillFilterChoices(filters) {
  const fill = (name, list, key) => {
    const select = filterForm.elements[name];
    if (select.options.length > 1) return;
    select.insertAdjacentHTML("beforeend", list.map(item =>
      `<option value="${esc(item[key])}">${esc(item.name)} · ${esc(item[key])}</option>`).join(""));
  };
  const years = filterForm.elements.fy;
  if (years.options.length <= 1) {
    years.insertAdjacentHTML("beforeend", filters.fiscal_years.map(year =>
      `<option value="${year}">FY${year}</option>`).join(""));
  }
  fill("account", filters.accounts, "account_id");
  fill("class", filters.classes, "class_code");
}

filterForm.addEventListener("input", applyFilters);
filterForm.addEventListener("change", applyFilters);
filterForm.addEventListener("submit", event => event.preventDefault());
searchInput.addEventListener("input", applyFilters);
for (const button of viewButtons) {
  button.addEventListener("click", () => {
    activeView = button.dataset.view;
    syncViewButtons();
    window.clearTimeout(filterTimer);
    updateLedgerFromControls();
  });
}
document.getElementById("jump-to-end").addEventListener("click", jumpToEnd);
document.getElementById("clear-filters").addEventListener("click", () => {
  filterForm.reset();
  searchInput.value = "";
  activeView = "active";
  syncViewButtons();
  applyFilters();
});

const initial = new URLSearchParams(window.location.search);
for (const name of ["fy", "voucher", "account", "type", "class"]) {
  if (initial.get(name)) filterForm.elements[name].value = initial.get(name);
}
if (viewButtons.some(button => button.dataset.view === initial.get("view"))) {
  activeView = initial.get("view");
}
searchInput.value = initial.get("q") || "";
syncViewButtons();
load(currentFilterQuery()).then(() => {
  const requested = Number(initial.get("txn"));
  if (Number.isInteger(requested) && requested > 0) openTransaction(requested);
}).catch(error => { tableBody.innerHTML = ""; console.error(error); });
