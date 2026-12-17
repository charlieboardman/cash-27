const statusOut = document.getElementById("settings-status");
const databaseStatus = document.getElementById("database-status");
const exportStatus = document.getElementById("export-status");
const stagedDatabase = document.getElementById("staged-database-import");
const importSummary = document.getElementById("database-import-summary");
const activateImportForm = document.getElementById("activate-database-import");
const recipientForm = document.getElementById("signout-recipient-form");
const recipientSave = document.getElementById("signout-recipient-save");
const recipientCancel = document.getElementById("signout-recipient-cancel");
const recipientStatus = document.getElementById("signout-recipient-status");
let stagedImportId = null;
let recipientCache = [];
let editingRecipient = null;
const esc = cashEsc;
const { t } = cashI18n;
const mutate = (url, body) => cashApi(url, { method: "POST", body });
const show = (text, error = false) => cashNotice(statusOut, text, error ? "danger" : "success");
// Database messages stay until the next step; some include a file path.
const showDatabase = (text, tone = "info") =>
  cashNotice(databaseStatus, text, tone, { fade: false });

function settingRow(item, kind, codeKey) {
  return `<li class="${item.active ? "" : "inactive"}"><div>
    <strong>${esc(item.name)}</strong><code>${esc(item[codeKey])}</code></div>
    <span class="status-pill ${item.active ? "success" : ""}" data-i18n>${item.active ? "On" : "Off"}</span>
    <button type="button" class="btn ghost" data-kind="${kind}" data-code="${esc(item[codeKey])}" data-i18n>
      ${item.active ? "Turn off" : "Turn on"}</button></li>`;
}


function recipientRow(item) {
  const aliases = item.aliases.length
    ? `<small>${esc(item.aliases.join(" · "))}</small>` : "";
  return `<li><div>
    <strong>${esc(item.name)}</strong>
    <code><a href="/signouts/${esc(item.slug)}">/signouts/${esc(item.slug)}</a></code>
    ${aliases}</div>
    <button type="button" class="btn ghost" data-edit-recipient="${esc(item.slug)}" data-i18n>Edit</button>
    <button type="button" class="btn ghost" data-remove-recipient="${esc(item.slug)}" data-i18n>Remove</button></li>`;
}

function showRecipient(text, error = false) {
  cashNotice(recipientStatus, text, error ? "danger" : "success",
    { fade: false });
}

function resetRecipientForm() {
  recipientForm.reset();
  editingRecipient = null;
  recipientSave.textContent = t(recipientSave.dataset.i18n = "Add recipient");
  recipientCancel.hidden = true;
}

let syncState;
function renderSyncState() {
  const sync = syncState;
  if (!sync) return;
  const when = value => new Date(value).toLocaleString(cashI18n.language);
  const state = document.getElementById("sync-state");
  state.textContent = !sync.configured
    ? t("Not set up. Generate a token for the Google Apps Script in gas/.")
    : !sync.token
      ? t("A token made before tokens were shown is in use. Generate or save a new one to see it.")
      : sync.last_completed_at
        ? t("Last completed {when}.", { when: when(sync.last_completed_at) })
        : t("Token set {when}. No run has completed yet.", { when: when(sync.token_created_at) });
  state.className = sync.stale ? "notice warning" : "";
}
document.addEventListener("language-change", renderSyncState);

function showSync(sync) {
  syncState = sync;
  renderSyncState();
  document.getElementById("sync-token").value = sync.token || "";
  document.getElementById("sync-copy").hidden = !sync.token;
  document.getElementById("sync-revoke").hidden = !sync.configured;
}

async function load() {
  const data = await cashApi("/api/settings");
  showSync(data.sync);
  document.getElementById("account-list").innerHTML = data.expense_accounts.map(item =>
    settingRow(item, "expense-account", "account_id")).join("") ||
    `<li class="empty-state compact" data-i18n>No account codes have been added.</li>`;
  document.getElementById("class-list").innerHTML = data.classes.map(item =>
    settingRow(item, "class", "class_code")).join("") ||
    `<li class="empty-state compact" data-i18n>No class codes have been added.</li>`;
  recipientCache = data.signout_recipients || [];
  document.getElementById("signout-recipient-list").innerHTML =
    recipientCache.map(recipientRow).join("") ||
    `<li class="empty-state compact" data-i18n>No signout recipients have been added.</li>`;
  cashI18n.apply(document.querySelector(".settings-page"));
  cashNotice(recipientStatus, data.signout_recipients_error || "",
    "danger", { fade: false });
}


for (const [formId, url, codeField, label] of [
  ["account-form", "/api/settings/expense-accounts", "account_id", "Account code"],
  ["class-form", "/api/settings/classes", "class_code", "Class code"],
]) {
  document.getElementById(formId).addEventListener("submit", async event => {
    event.preventDefault();
    const form = new FormData(event.target);
    try {
      await mutate(url, { submission_id: cashUUID(),
        [codeField]: form.get(codeField), name: form.get("name") });
      event.target.reset(); show(t(`${label} added.`)); await load();
    } catch (error) { show(cashI18n.error(error), true); }
  });
}

document.querySelector(".settings-page").addEventListener("click", async event => {
  const button = event.target.closest("button[data-kind]");
  if (!button) return;
  try {
    await mutate(`/api/settings/${button.dataset.kind}/${encodeURIComponent(button.dataset.code)}/toggle`,
      { submission_id: cashUUID() });
    await load();
  } catch (error) { show(cashI18n.error(error), true); }
});

document.getElementById("export-database").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  cashNotice(exportStatus, t("Preparing database export…"), "success", { fade: false });
  try {
    const response = await cashApi("/api/settings/database/export", { method: "POST", raw: true });
    await cashSaveDownload(response, "cash-27-database.sql");
    cashNotice(exportStatus, t("Database export downloaded."));
  } catch (error) { cashNotice(exportStatus, cashI18n.error(error), "danger"); }
  finally { button.disabled = false; }
});

document.getElementById("validate-database-import").addEventListener(
  "submit", async event => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    stagedDatabase.hidden = true;
    showDatabase(t("Validating database, ledger, documents, and reports…"));
    try {
      const result = await cashApi("/api/settings/database/import/validate", {
        method: "POST", formData: new FormData(event.target) });
      stagedImportId = result.import_id;
      const summary = result.summary;
      const values = [
        ["Transactions", summary.transactions],
        ["Active transactions", summary.active_transactions],
        ["Transaction dates", summary.first_transaction_date
          ? `${summary.first_transaction_date} – ${summary.last_transaction_date}` : t("None")],
        ["Vouchers", summary.vouchers], ["Documents", summary.documents],
        ["Database version", summary.schema_version],
      ];
      importSummary.innerHTML = values.map(([label, value]) =>
        `<div><dt data-i18n>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join("");
      cashI18n.apply(importSummary);
      activateImportForm.reset();
      activateImportForm.querySelector("button").disabled = true;
      stagedDatabase.hidden = false;
      showDatabase(t("The export is valid."), "success");
    } catch (error) {
      stagedImportId = null; showDatabase(cashI18n.error(error), "danger");
    } finally { button.disabled = false; }
  });

activateImportForm.elements.confirmation.addEventListener("input", () => {
  activateImportForm.querySelector("button").disabled =
    activateImportForm.elements.confirmation.value !== "REPLACE DATABASE";
});

activateImportForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!stagedImportId || !(await cashConfirm(t("Replace the current database?"), {
    message: t("The validated import becomes the database. The current one is saved to the backups directory."),
    confirmLabel: t("Replace database"), cancelLabel: t("Cancel"), danger: true }))) return;
  const button = event.submitter;
  button.disabled = true;
  showDatabase(t("Activating imported database…"));
  try {
    const form = new FormData(event.target);
    const result = await mutate("/api/settings/database/import/activate", {
      import_id: stagedImportId,
      confirmation: form.get("confirmation"),
      admin_password: form.get("admin_password") });
    stagedImportId = null; stagedDatabase.hidden = true;
    showDatabase(t("Database activated. Previous database saved at {path}.", { path: result.previous_database }), "success");
    await load();
  } catch (error) {
    showDatabase(cashI18n.error(error), "danger"); button.disabled = false;
  }
});

recipientForm.addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const aliases = form.elements.aliases.value.split("\n")
    .map(alias => alias.trim()).filter(Boolean);
  const editing = editingRecipient;
  try {
    const path = editing ? `/${encodeURIComponent(editing)}` : "";
    await cashApi(`/api/settings/signout-recipients${path}`, {
      method: editing ? "PATCH" : "POST", body: { name: form.elements.name.value, aliases } });
    resetRecipientForm();
    await load();
    showRecipient(t(editing ? "Signout recipient saved." : "Signout recipient added."));
  } catch (error) { showRecipient(cashI18n.error(error), true); }
});

recipientCancel.addEventListener("click", resetRecipientForm);

document.getElementById("signout-recipient-list").addEventListener("click", async event => {
  const edit = event.target.closest("button[data-edit-recipient]");
  if (edit) {
    const item = recipientCache.find(recipient =>
      recipient.slug === edit.dataset.editRecipient);
    if (!item) return;
    editingRecipient = item.slug;
    recipientForm.elements.name.value = item.name;
    recipientForm.elements.aliases.value = item.aliases.join("\n");
    recipientSave.textContent = t(recipientSave.dataset.i18n = "Save recipient");
    recipientCancel.hidden = false;
    recipientForm.elements.name.focus();
    return;
  }
  const remove = event.target.closest("button[data-remove-recipient]");
  if (!remove) return;
  if (!(await cashConfirm(t("Remove signout recipient?"), {
    confirmLabel: t("Remove"), cancelLabel: t("Cancel"), danger: true }))) return;
  try {
    await cashApi(
      `/api/settings/signout-recipients/${encodeURIComponent(remove.dataset.removeRecipient)}`,
      { method: "DELETE" });
    if (editingRecipient === remove.dataset.removeRecipient) resetRecipientForm();
    await load();
    showRecipient(t("Signout recipient removed."));
  } catch (error) { showRecipient(cashI18n.error(error), true); }
});

load();

const syncStatus = document.getElementById("sync-status");
const replaceSync = async () => !syncState?.configured || cashConfirm(t("Replace the token?"), {
  message: t("The Drive backup script stops working until it has the new one."),
  confirmLabel: t("Replace token"), cancelLabel: t("Cancel"), danger: true });
async function saveSync(token) {
  try {
    const result = await mutate("/api/settings/sync-token", token === undefined ? {} : { token });
    showSync(result.sync);
    cashNotice(syncStatus, t("Token saved."));
  } catch (error) { cashNotice(syncStatus, cashI18n.error(error), "danger"); }
}
document.getElementById("sync-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (await replaceSync()) saveSync(document.getElementById("sync-token").value);
});
document.getElementById("sync-generate").addEventListener("click", async () => {
  if (await replaceSync()) saveSync();
});
document.getElementById("sync-copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(document.getElementById("sync-token").value);
    cashNotice(syncStatus, t("Token copied."));
  } catch {
    document.getElementById("sync-token").select();
    cashNotice(syncStatus, t("Copy the selected token."), "info");
  }
});
document.getElementById("sync-revoke").addEventListener("click", async () => {
  if (!(await cashConfirm(t("Revoke the token?"), {
    message: t("The Drive backup stops until a new token is set."),
    confirmLabel: t("Revoke token"), cancelLabel: t("Cancel"), danger: true }))) return;
  try {
    const result = await cashApi("/api/settings/sync-token", { method: "DELETE" });
    showSync(result.sync);
    cashNotice(syncStatus, t("Token revoked."));
  } catch (error) { cashNotice(syncStatus, cashI18n.error(error), "danger"); }
});

document.getElementById("user-password-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  const status = document.getElementById("user-password-status");
  button.disabled = true;
  try {
    await mutate("/api/settings/user-password", {
      password: form.elements.password.value,
      confirmation: form.elements.confirmation.value });
    form.reset();
    cashNotice(status, t("Employee password saved."));
  } catch (error) {
    cashNotice(status, cashI18n.error(error), "danger");
  } finally {
    button.disabled = false;
  }
});
