/* Capture: assemble one ordered document from camera photos or existing files. */
const esc = cashEsc;
const { t } = cashI18n;
const pageCount = count => t(count === 1 ? "{count} page" : "{count} pages", { count });
const pickerRoot = document.getElementById("capture-document-picker");
const go = document.getElementById("go");
const statusOut = document.getElementById("status");
const inboxList = document.getElementById("inbox");
const documentPicker = createOrderedDocumentPicker(pickerRoot, {
  translate: t,
  onError: message => { statusOut.textContent = message; },
});

pickerRoot.addEventListener("document-picker-change", event => {
  go.disabled = event.detail.count === 0;
  if (event.detail.count) {
    statusOut.textContent = "";
    document.getElementById("capture-saved").hidden = true;
  }
});

go.addEventListener("click", async () => {
  go.disabled = true;
  try {
    const prepared = await documentPicker.preparedFiles((page, total) => {
      statusOut.textContent = t("Preparing page {page} of {total}…", { page, total });
    });
    const form = new FormData();
    prepared.forEach(file => form.append("files", file, file.name));
    statusOut.textContent = t("Uploading document…");
    await cashApi("/api/documents/capture-merge", { method: "POST", formData: form });
    const pages = documentPicker.count;
    documentPicker.clear();
    statusOut.textContent = "";
    const saved = document.getElementById("capture-saved");
    cashNotice(saved, t("Saved to the inbox ({pages}). Take the next photo when you are ready.",
      { pages: pageCount(pages) }), "success", { fade: false });
    saved.scrollIntoView({ block: "nearest" });
    await loadInbox();
  } catch (error) {
    statusOut.textContent = cashI18n.error(error);
  } finally {
    go.disabled = documentPicker.count === 0;
  }
});

let inboxFingerprint = null;
let inboxFailures = 0;
const offlineNotice = document.getElementById("inbox-offline");
async function loadInbox() {
  let documents;
  try {
    documents = await cashInbox();
  } catch (error) {
    inboxFailures += 1;
    // Keep the last list through a brief outage; say so after repeated failures.
    if (inboxFingerprint === null) {
      inboxList.innerHTML = `<li class="empty-state"><strong>${t("Documents could not be loaded")}</strong>
        <span>${esc(cashI18n.error(error))}</span></li>`;
    } else if (inboxFailures >= 3) offlineNotice.hidden = false;
    return;
  }
  inboxFailures = 0;
  offlineNotice.hidden = true;
  const fingerprint = JSON.stringify(documents);
  if (fingerprint === inboxFingerprint) return;
  inboxFingerprint = fingerprint;
  window.cashRefreshNavCounts?.();
  inboxList.innerHTML = "";
  for (const uploaded of documents) {
    const item = document.createElement("li");
    item.innerHTML = `<span class="pdf-mark" aria-hidden="true">PDF</span>
      <span class="evidence-copy"><strong>${esc(uploaded.display_name ||
        `${t("Document")} ${uploaded.document_id.slice(0, 8)}`)}</strong>
      <span>${esc(pageCount(uploaded.page_count || "?"))} · ${esc(uploaded.created_at ? new Date(uploaded.created_at).toLocaleString(cashI18n.language, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}) : "")}</span>
      ${cashDocumentProcessing(uploaded)}
      ${uploaded.qr ? `<span>${esc(t(uploaded.qr.message))}</span>` : ""}</span>
      <a class="btn" href="${esc(uploaded.url)}">${esc(cashI18n.t("Review"))}${uploaded.qr?.review_url ? ` ${esc(uploaded.qr.detected_id)}` : ""}</a>`;
    inboxList.appendChild(item);
  }
  if (!documents.length) inboxList.innerHTML =
    `<li class="empty-state"><strong>${t("The inbox is empty")}</strong></li>`;
}

loadInbox().catch(() => {});
cashWatchInbox(loadInbox);
document.addEventListener("language-change", () => {
  inboxFingerprint = null;
  loadInbox();
});
