// Click a column header in any table.list to sort by it (or Enter/Space on it). Cells may carry data-sort: a number
// (e.g. a timestamp) or text to sort on instead of what's shown; data-sort="" marks a blank ("never", "none").
// Order: numbers, then text (case-insensitive, "2" before "10"), then blanks, which stay last both ways.
const textOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const sortKey = (cell) => {
  const t = (cell?.dataset.sort ?? cell?.innerText ?? "").trim();
  if (!t) return { blank: true };
  return /^-?[\d,]*\.?\d+%?$/.test(t) ? { n: parseFloat(t.replace(/[%,]/g, "")) } : { t };
};
const compare = (x, y) => {
  if (x.n !== undefined && y.n !== undefined) return x.n - y.n;
  if (x.n !== undefined || y.n !== undefined) return x.n !== undefined ? -1 : 1;
  return textOrder.compare(x.t, y.t);
};
document.querySelectorAll("table.list").forEach((table) => {
  const heads = [...table.querySelectorAll("thead th")];
  heads.forEach((th, col) => {
    if (!th.textContent.trim()) return;  // a checkbox or buttons column: nothing to sort on
    th.style.cursor = "pointer";
    th.title = "Sort";
    th.tabIndex = 0;
    const sort = () => {
      const body = table.tBodies[0];
      const dir = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
      heads.forEach((h) => { h.removeAttribute("aria-sort"); h.classList.remove("asc", "desc"); });
      th.setAttribute("aria-sort", dir); th.classList.add(dir === "ascending" ? "asc" : "desc");
      body.querySelectorAll("tr.yearrow").forEach((r) => r.remove());  // year headings only make sense by date
      const sign = dir === "ascending" ? 1 : -1;
      const rows = [...body.rows].map((r) => [r, sortKey(r.cells[col])]).sort(([, x], [, y]) =>
        x.blank || y.blank ? (x.blank ? 1 : 0) - (y.blank ? 1 : 0) : compare(x, y) * sign);
      rows.forEach(([r]) => body.appendChild(r));
    };
    th.addEventListener("click", sort);
    th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); sort(); } });
  });
});
