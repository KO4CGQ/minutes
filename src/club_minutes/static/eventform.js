// The event form, on its own page or loaded into the Calendar's event window (so no inline script: it wouldn't run there),
// and the which-dates question for a repeating event (the Calendar's Edit and Delete, or the form's own page on Save).
(() => {
  const ours = (f) => f && f.getAttribute("action") === "/calendar/save";
  // the last menu: the unit's choices that fit the start day ("on Tuesday & Thursday" only for a Tuesday or Thursday)
  const options = (f) => {
    const sel = f.elements.repeat, unit = f.elements.unit; if (!sel || !unit) return;
    const d = new Date(f.elements.date.value + "T12:00"), wd = isNaN(d) ? -1 : (d.getDay() + 6) % 7, was = sel.value;
    sel.replaceChildren(...[...f.querySelector("template.repopts").content.children]
      .filter((o) => o.dataset.unit === unit.value && (!o.dataset.days || o.dataset.days.split(",").includes(String(wd)))).map((o) => o.cloneNode(true)));
    if ([...sel.options].some((o) => o.value === was)) sel.value = was;
    f.querySelector("#weeks").hidden = sel.value !== "monthly_weeks";  // the week boxes only for "on some Tuesdays"
    f.querySelector("#days").hidden = sel.value !== "weekly_days";  // the day boxes only for "on (select days)"
  };
  document.addEventListener("input", (e) => {  // a change made: Cancel throws it away, so it says so
    const f = e.target.form, c = ours(f) && f.querySelector(".evcancel");
    if (c) c.textContent = "Discard";
  });
  document.addEventListener("change", (e) => {
    const f = e.target.form;
    if (!ours(f)) return;
    const c = f.querySelector(".evcancel"); if (c) c.textContent = "Discard";
    if (["unit", "repeat"].includes(e.target.name)) options(f);
    if (e.target.name !== "date" || !f.elements.repeat) return;
    // the Repeats menu names the start day ("Monthly on the 2nd Tuesday"): reword it when the date changes
    const d = new Date(e.target.value + "T12:00"); if (isNaN(d)) return;
    const day = d.toLocaleDateString("en-US", { weekday: "long" }), n = Math.floor((d.getDate() - 1) / 7) + 1;
    const th = (x) => x + (x % 100 >= 11 && x % 100 <= 13 ? "th" : { 1: "st", 2: "nd", 3: "rd" }[x % 10] || "th");
    const month = d.toLocaleDateString("en-US", { month: "long" }), nth = n <= 4 ? th(n) : "last";
    const words = { weekly: `on ${day}`, monthly: `on the ${th(d.getDate())}`, monthly_weekday: `on the ${nth} ${day}`, monthly_last: `on the last ${day}`,
      monthly_weeks: `on some ${day}s (pick the weeks)`, yearly: `on ${month} ${d.getDate()}`, yearly_weekday: `on the ${nth} ${day} of ${month}` };
    f.querySelector("template.repopts").content.querySelectorAll("option").forEach((o) => { if (words[o.value]) o.textContent = words[o.value]; });
    if (f.elements.repeat.value !== "weekly_days")  // the day boxes start from the new day
      f.querySelectorAll("#days input").forEach((x, i) => x.checked = i === (d.getDay() + 6) % 7);
    options(f);
  });
  // which dates, as calendar apps ask: the page's dialog.scopepick; done(choice) unless Cancel
  const pick = (del, done) => {
    document.querySelectorAll("details.evmenu[open]").forEach((m) => m.open = false);  // the ••• menu it was picked from
    const dlg = document.querySelector("dialog.scopepick"), h = dlg.querySelector("h2");
    h.textContent = del ? h.dataset.delete : h.dataset.save;
    dlg.classList.toggle("del", del);
    dlg.querySelectorAll("button").forEach((x) => x.onclick = () => { dlg.close(); if (x.value) done(x.value); });
    dlg.showModal();
  };
  // Save or Delete on a form with no choice yet. Captured on document, so it runs before base.html's "Are you sure?":
  // for Delete, the choice is the confirmation.
  document.addEventListener("submit", (e) => {
    const f = e.target, b = e.submitter;
    if (!f.hasAttribute("data-scope-pick") || f.elements.scope.value) return;
    e.preventDefault(); e.stopImmediatePropagation();
    const del = !ours(f) || (!!b && b.classList.contains("evdelete"));
    pick(del, (v) => { f.elements.scope.value = v; if (del && b) b.removeAttribute("data-confirm"); f.requestSubmit(b || null); });
  }, true);
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-scope-pick]");  // the Calendar's Edit on a repeating event: which dates, then the form for them
    if (a && !(e.ctrlKey || e.metaKey || e.shiftKey || e.button)) {
      e.preventDefault(); e.stopImmediatePropagation();
      return pick(false, (v) => { const u = new URL(a.href); u.searchParams.set("scope", v); a.href = u; a.removeAttribute("data-scope-pick"); a.click(); });
    }
    const b = e.target.closest("#plugin-picks button[data-url]");  // a plugin's link chip fills Online link
    if (b && ours(b.form)) { const o = b.form.elements.online; o.value = b.dataset.url; o.focus(); }
  }, true);
})();
