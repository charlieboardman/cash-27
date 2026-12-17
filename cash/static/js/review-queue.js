/* Queue filtering, row navigation and the selected record's identity. */
function createReviewQueue({ state, els, selectItem, compactReviewLayout }) {
  const esc = cashEsc, { t } = cashI18n;

  function keyFor(item) {
    return `${item.kind}:${item.id}`;
  }

  function itemDescription(item) {
    const primary = item.kind === "withdrawal" ? t(item.label) : item.label;
    const secondary = ["settlement", "addendum"].includes(item.kind) ||
      (item.kind === "count" && item.secondary === "Matched") ? t(item.secondary) : item.secondary;
    return [primary || item.id, secondary].filter(Boolean).join(" · ");
  }

  function matchesItem(item, tokens) {
    const text = [item.id, item.kind, item.type_label, t(item.type_label), itemDescription(item), item.date,
      item.usd, item.mxn, cashMoney(item.usd), cashMoney(item.mxn), ...(item.badges || []).map(label => t(label))]
      .join(" ").toLowerCase();
    return tokens.every(token => text.includes(token));
  }

  function renderDrawerIdentity(item) {
    if (!item) {
      els.drawerIdentity.innerHTML = "";
      return;
    }
    const amounts = [item.usd != null ? `USD ${cashMoney(item.usd)}` : "",
      item.mxn != null ? `MXN ${cashMoney(item.mxn)}` : ""].filter(Boolean);
    els.drawerIdentity.innerHTML = `<h2 id="review-drawer-title">${esc(item.id)}</h2>
      <p>${esc(t(item.type_label))} · ${esc(itemDescription(item))}</p>
      ${amounts.length ? `<div class="review-drawer-amounts">${amounts.map(amount =>
        `<strong>${esc(amount)}</strong>`).join("")}</div>` : ""}
      ${(item.badges || []).length ? `<div class="badge-row">${item.badges.map(badge =>
        `<span class="badge">${esc(t(badge))}</span>`).join("")}</div>` : ""}`;
  }

  // Beside the table the drawer keeps the keyboard where it is, so arrow keys
  // keep moving through the list. As a full-screen layer it takes focus and
  // gives it back to the row that opened it.
  let drawerOpener = null;
  function setWorkspaceOpen(open) {
    const wasOpen = !els.drawer.hidden;
    els.drawer.hidden = !open;
    els.layout.classList.toggle("workspace-open", open);
    renderDrawerIdentity(open ? state.selectedItem : null);
    if (!compactReviewLayout()) return;
    if (open && !wasOpen) {
      drawerOpener = state.selectedKey;
      els.closeDrawer.focus();
    } else if (!open && wasOpen) {
      (els.list.querySelector(`[data-key="${CSS.escape(drawerOpener)}"]`) || els.list.closest("table")).focus();
      drawerOpener = null;
    }
  }

  function currentFilteredItems() {
    const tokens = els.filter.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return state.items.filter(item => {
      if (state.mode === "transactions" && item.kind === "expense_report") return false;
      if (state.mode === "submissions" && item.kind !== "expense_report") return false;
      if (state.mode === "transactions" && state.needFilter !== "all") {
        const matches = state.needFilter === "codes" ? item.needs.includes("codes")
          : item.needs.some(need => ["receipt", "voucher", "count", "addendum"].includes(need));
        if (!matches) return false;
      }
      return !tokens.length || matchesItem(item, tokens);
    });
  }

  /* ---- work list ---------------------------------------------------------- */

  function updateRecordNavigation(visible = currentFilteredItems()) {
    const index = visible.findIndex(item => keyFor(item) === state.selectedKey);
    els.previousRecord.disabled = index <= 0;
    els.nextRecord.disabled = index < 0 || index >= visible.length - 1;
  }

  function renderWorklist() {
    const visible = currentFilteredItems();
    const focused = els.list.contains(document.activeElement) && document.activeElement.dataset.key;
    els.list.innerHTML = "";
    visible.forEach(item => {
      const row = document.createElement("tr");
      const selected = keyFor(item) === state.selectedKey;
      row.dataset.key = keyFor(item);
      row.className = `review-summary-row${selected ? " selected" : ""}`;
      row.tabIndex = 0;
      row.setAttribute("aria-expanded", String(selected));
      row.setAttribute("aria-selected", String(selected));
      const record = item.id;
      const details = itemDescription(item);
      row.innerHTML = `<td class="txn-id">${esc(record)}</td>
        <td class="col-date">${esc(item.date || "—")}</td><td>${esc(t(item.type_label))}</td>
        <td class="review-record-details">${esc(details)}</td>
        <td class="num col-rows">${item.row_count ?? "—"}</td>
        <td class="num col-cash">${item.usd == null ? "—" : cashMoney(item.usd)}</td>
        <td class="num col-cash">${item.mxn == null ? "—" : cashMoney(item.mxn)}</td>
        <td><span class="badge-row">${(item.badges || []).map(b =>
          `<span class="badge">${esc(t(b))}</span>`).join("")}</span></td>`;
      row.addEventListener("click", () => selectItem(item));
      els.list.appendChild(row);
    });
    setWorkspaceOpen(Boolean(state.selectedItem));
    if (focused && !compactReviewLayout()) {
      const key = state.selectedKey || focused;
      els.list.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus();
    }
    updateRecordNavigation(visible);
    els.empty.hidden = visible.length !== 0;
    const reports = state.items.filter(item => item.kind === "expense_report").length;
    const counts = { submissions: reports, transactions: state.items.length - reports };
    for (const tab of els.tabs) tab.querySelector(".count-pill").textContent = counts[tab.dataset.reviewMode];
    const count = counts[state.mode];
    const noun = state.mode === "submissions" ? "expense report" : "transaction";
    els.summary.textContent = t(`{count} ${noun}${count === 1 ? "" : "s"} to review`, { count }) +
      (visible.length !== count ? ` · ${t("{count} shown", { count: visible.length })}` : "");
  }

  async function loadWorklist() {
    const data = await cashApi("/api/review/worklist");
    state.items = data.items;
    state.attachmentTargets = data.attachment_targets;
    if (state.selectedItem) {
      state.selectedItem = state.items.find(item => keyFor(item) === state.selectedKey) || state.selectedItem;
    }
    renderWorklist();
  }

  function setMode(mode) {
    state.mode = mode;
    const reports = mode === "submissions";
    els.workHeading.textContent = t(reports ? "Expense reports" : "Transactions");
    for (const button of els.tabs) {
      const selected = button.dataset.reviewMode === mode;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
    els.list.closest("table").classList.toggle("reports-mode", reports);
    els.needFilter.disabled = reports;
    els.needFilterLabel.hidden = reports;
  }

  async function selectAdjacentRecord(direction) {
    const visible = currentFilteredItems();
    if (!visible.length) return;
    const current = visible.findIndex(item => keyFor(item) === state.selectedKey);
    const next = current < 0 ? 0 : current + direction;
    if (next < 0 || next >= visible.length) return;
    await selectItem(visible[next]);
  }

  els.filter.addEventListener("input", renderWorklist);
  els.needFilter.addEventListener("change", () => {
    state.needFilter = els.needFilter.value;
    renderWorklist();
  });

  els.previousRecord.addEventListener("click", () => selectAdjacentRecord(-1));
  els.nextRecord.addEventListener("click", () => selectAdjacentRecord(1));
  els.closeDrawer.addEventListener("click", () => {
    if (state.selectedItem) selectItem(state.selectedItem);
  });

  els.list.addEventListener("keydown", event => {
    if (!["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) return;
    const visible = currentFilteredItems();
    if (!visible.length) return;
    event.preventDefault();
    const index = visible.findIndex(item => keyFor(item) === event.target.closest("tr")?.dataset.key);
    const next = index + ({ ArrowDown: 1, ArrowUp: -1, Enter: 0 })[event.key];
    if (visible[next]) selectItem(visible[next]);
  });

  return { keyFor, itemDescription, matchesItem, loadWorklist, renderWorklist,
    setWorkspaceOpen, setMode, currentFilteredItems, selectAdjacentRecord };
}
