const statusOut = document.getElementById("report-status");
const fyInput = document.getElementById("report-fy");
const { t } = cashI18n;
const formatInput = document.getElementById("report-format");
const show = (text, tone) => cashNotice(statusOut, text, tone);
const startMonth = Number(fyInput.dataset.fyStartMonth);

// Matches prep.fiscal_year_for: FY N starts in year N - 1.
function fiscalYearFor(isoDate) {
  const [year, month] = isoDate.split("-").map(Number);
  return month >= startMonth ? year + 1 : year;
}

// Include periods from old links even when outside the normal range.
const currentFy = fiscalYearFor(cashToday());
const firstFy = Number(fyInput.dataset.firstFy) || currentFy;
const selectedFy = Number(fyInput.dataset.selected) || currentFy;
for (let year = Math.max(currentFy, firstFy, selectedFy); year >= Math.min(currentFy, firstFy, selectedFy); year--) {
  const option = new Option(`FY${year}`, year);
  if (year === currentFy) {
    option.dataset.i18n = "FY{year} (current)";
    option.dataset.year = year;
  }
  fyInput.add(option);
}
const allYears = new Option("All years", "");
allYears.dataset.i18n = "All years";
fyInput.add(allYears);
fyInput.value = fyInput.dataset.selected;

const query = () => new URLSearchParams(new FormData(fyInput.form));

function updatePeriod() {
  const year = Number(fyInput.value);
  fyInput.form.elements.end.min = fyInput.form.elements.start.value;
  const format = new Intl.DateTimeFormat(cashI18n.language, {month: "long", day: "numeric", year: "numeric"});
  document.getElementById("period-description").textContent = !fyInput.value
    ? t("All fiscal years.")
    : t("FY{year}: {start} to {end}.", { year,
      start: format.format(new Date(year - 1, startMonth - 1, 1)),
      end: format.format(new Date(year, startMonth - 1, 0)) });
  document.getElementById("bk-download").href = `/api/export/bookkeeper.zip?${query()}`;
}
fyInput.form.addEventListener("input", updatePeriod);
document.getElementById("bk-download").addEventListener("click", event => {
  if (!fyInput.form.reportValidity()) event.preventDefault();
});
document.addEventListener("language-change", updatePeriod);
updatePeriod();

document.getElementById("download-report").addEventListener("click", async event => {
  if (!fyInput.form.reportValidity()) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const response = await cashApi(`/api/export/transactions.${formatInput.value}?${query()}`, { raw: true });
    await cashSaveDownload(response, `report.${formatInput.value}`);
    const unallocated = Number(response.headers.get("X-Report-Unallocated") || 0);
    const unresolved = Number(response.headers.get("X-Report-Unresolved-Basis") || 0);
    const problems = [];
    if (unallocated) problems.push(t(unallocated === 1 ? "1 purchase needs an account code"
      : "{count} purchases need an account code", { count: unallocated }));
    if (unresolved) problems.push(t(unresolved === 1 ? "1 MXN item needs a recorded USD value"
      : "{count} MXN items need a recorded USD value", { count: unresolved }));
    if (problems.length) show(`${t("Downloaded.")} ${problems.join("; ")}.`, "warning");
    else show(t("Downloaded."));
  } catch (error) { show(cashI18n.error(error), "danger"); }
  finally { button.disabled = false; }
});
