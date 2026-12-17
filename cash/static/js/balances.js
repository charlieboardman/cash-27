/* Current balances: safe state, count vs books, signout custody list. */
const els = {
  message: document.getElementById("balances-message"),
  safeFigures: document.getElementById("safe-figures"),
  safeTotals: document.getElementById("safe-totals"),
  signoutList: document.getElementById("signout-list"),
  signoutsSummary: document.getElementById("signouts-summary"),
  closedSignouts: document.getElementById("closed-signouts"),
  closedSignoutList: document.getElementById("closed-signout-list"),
  closedSignoutsCount: document.getElementById("closed-signouts-count"),
  count: document.getElementById("count"),
  delta: document.getElementById("delta"),
  correction: document.getElementById("correction"),
};

let lastComparison = null;
let poolRate = null;
let usePoolRate = false;
function selectPoolRate(selected) {
  usePoolRate = selected;
  const button = document.getElementById("use-pool-rate");
  button.setAttribute("aria-pressed", String(selected));
  els.correction.elements.rate.required = !selected && Number(lastComparison?.delta.mxn) > 0;
}
const esc = cashEsc;
const money = cashMoney;
const { t } = cashI18n;

function figures(balance) {
  return `<div class="balance-figures-row">
    <span><small>USD</small><strong>${money(balance.usd)}</strong></span>
    <span><small>MXN</small><strong>${money(balance.mxn)}</strong></span>
    ${Number(balance.mxn) ? `<span class="basis"><small>${t("USD value")}</small>
      <strong>${money(balance.basis_usd)}</strong></span>` : ""}
  </div>`;
}
function render(data) {
  els.safeFigures.innerHTML = figures(data.safe);
  // Open signouts age downward so the most stale stay on top; closed ones
  // rest collapsed below, newest first.
  const open = data.signouts.filter(s => s.open);
  const closed = data.signouts.filter(s => !s.open).reverse();
  const row = s => `<li class="${s.open ? "open" : "closed"}">
    <a class="signout-link" href="/${esc(s.voucher_id)}">
      <span class="signout-id">${esc(s.voucher_id)}</span>
      <span class="signout-copy"><strong>${esc(s.recipient || "—")}</strong>
        <small>${esc(s.purpose || "")}</small></span>
      <span class="signout-cash">
        <b>USD ${money(s.balance.usd)}</b>
        ${Number(s.balance.mxn) ? `<b>MXN ${money(s.balance.mxn)}</b>` : ""}
        ${Number(s.balance.mxn) ? `<span class="signout-basis">${t("USD value")}
          <b>${money(s.balance.basis_usd)}</b></span>` : ""}
      </span>
      ${s.open ? `<span class="status-pill warning">${t("Open")}</span>` : ""}
    </a>
    ${s.open && s.reasons.length
      ? `<p class="signout-reasons">${s.reasons.map(reason => esc(t(cashLabels.reason(reason)))).join(" · ")}</p>` : ""}
  </li>`;
  const emptyLabel = closed.length ? "No open signouts" : "No signouts yet.";
  els.signoutList.innerHTML = open.length
    ? open.map(row).join("")
    : `<li class="empty-state compact"><strong data-i18n="${emptyLabel}">${esc(cashI18n.t(emptyLabel))}</strong></li>`;
  // Only the inner list is rebuilt, so an expanded section stays expanded
  // across reloads of the data.
  els.closedSignoutList.innerHTML = closed.map(row).join("");
  els.closedSignoutsCount.textContent = closed.length;
  els.closedSignouts.hidden = !closed.length;
  const totals = data.totals;
  els.signoutsSummary.textContent = t("{count} open · {total} total",
    { count: totals.open_count, total: data.signouts.length });
  els.safeTotals.textContent = t("Safe plus signouts: USD {usd} · MXN {mxn}.",
    { usd: money(totals.tracked_usd), mxn: money(totals.tracked_mxn) }) + " " +
    t(totals.open_count === 1 ? "1 open signout worth USD {value}." : "{count} open signouts worth USD {value}.",
      { count: totals.open_count, value: money(totals.open_signout_value_usd) });
}

let balances;
async function load() {
  balances = await cashApi("/api/balances");
  render(balances);
}
document.addEventListener("language-change", () => { if (balances) render(balances); });

function clearComparison() {
  lastComparison = null;
  selectPoolRate(false);
  els.delta.textContent = t("Compare again after changing the count.");
  els.correction.hidden = true;
}


els.count.addEventListener("submit", async event => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const result = await cashApi("/api/balances/safe-count", { method: "POST",
      body: { usd: form.get("usd"), mxn: form.get("mxn") } });
    lastComparison = result;
    selectPoolRate(false);
    // Use the same book snapshot as the comparison, including unrounded basis.
    const mxn = Number(result.book.mxn), basis = Number(result.book.basis_usd);
    const rate = mxn > 0 && basis > 0 ? mxn / basis : NaN;
    poolRate = Number.isFinite(rate) && Number(rate.toFixed(3)) > 0 ? rate.toFixed(3) : null;
    document.getElementById("use-pool-rate").disabled = poolRate === null;
    document.getElementById("pool-rate-value").textContent = poolRate ? `(${poolRate})` : "";
    const parts = [];
    if (Number(result.delta.usd)) parts.push(`USD ${money(result.delta.usd)}`);
    if (Number(result.delta.mxn)) parts.push(`MXN ${money(result.delta.mxn)}`);
    els.delta.innerHTML = parts.length
      ? `<strong data-i18n>Difference</strong> · ${parts.join(" · ")}`
      : "<strong data-i18n>The count matches.</strong>";
    cashI18n.apply(els.delta);
    // Every count is saved, matched or not, so its signed sheet is on file.
    els.correction.hidden = false;
    els.correction.elements.reason.required = parts.length > 0;
    const rateNeeded = Number(result.delta.mxn) > 0;
    document.getElementById("correction-rate").hidden = !rateNeeded;
    els.correction.elements.rate.required = rateNeeded;
  } catch (error) { els.delta.textContent = cashI18n.error(error); }
});

document.getElementById("use-pool-rate").addEventListener("click", () => {
  if (!lastComparison || poolRate === null) return;
  selectPoolRate(!usePoolRate);
  if (usePoolRate) els.correction.elements.rate.value = "";
});

els.correction.elements.rate.addEventListener("input", () => selectPoolRate(false));

els.count.addEventListener("input", () => {
  if (lastComparison) clearComparison();
});

els.correction.addEventListener("submit", async event => {
  event.preventDefault();
  if (!lastComparison) return;
  const fields = new FormData(event.target);
  const reason = fields.get("reason");
  let rate = null;
  if (Number(lastComparison.delta.mxn) > 0 && !usePoolRate) {
    rate = Number.parseFloat(fields.get("rate") || "");
    if (!Number.isFinite(rate) || rate <= 0) {
      els.delta.textContent = t("Enter a positive MXN per USD rate.");
      return;
    }
  }
  const button = event.submitter;
  if (button) button.disabled = true;
  try {
    els.delta.textContent = t("Saving…");
    const body = {
      date: cashToday(), reason,
      expected_ledger_revision: lastComparison.ledger_revision,
      usd: lastComparison.count.usd,
      mxn: lastComparison.count.mxn,
    };
    if (usePoolRate && Number(lastComparison.delta.mxn) > 0) body.use_pool_rate = true;
    if (rate != null) {
      body.assigned_rate_milli = Math.round(rate * 1000);
    }
    const saved = await cashCommand("/api/balances/safe-count/correct", body);
    event.target.reset();
    event.target.hidden = true;
    lastComparison = null;
    selectPoolRate(false);
    els.delta.innerHTML = `<div class="count-saved">
      <strong><span data-i18n="Count saved">${esc(cashI18n.t("Count saved"))}</span> · Txn-${esc(saved.count_id)}</strong>
      <div class="count-saved-actions">
        <a class="btn primary" href="${esc(saved.print_url)}" target="_blank" rel="noopener" data-i18n="Print count sheet">${esc(cashI18n.t("Print count sheet"))}</a>
        <a class="btn ghost" href="/review?item=count:${encodeURIComponent(saved.count_id)}" data-i18n="Review count">${esc(cashI18n.t("Review count"))}</a>
      </div>
    </div>`;
    await load();
  } catch (error) {
    els.delta.textContent = cashI18n.error(error);
  } finally {
    if (button) button.disabled = false;
  }
});

load();
