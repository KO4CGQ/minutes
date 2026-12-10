// The "Due" choice (templates/_macros.html due_choice): typing in the date or the number picks its option, the number is
// required only for "N days before…", and the date it comes to shows beside it. dueChoices(root) can be called again for
// a dialog filled in later. Without this script the choice still works; the server checks it.
function dueChoices(root = document) {
  root.querySelectorAll(".duechoice").forEach((f) => {
    const q = (s) => f.querySelector(s), rel = q("[value=rel]").checked, n = q("[name=rel_n]");
    n.required = rel;
    let t = "";
    if (rel && f.dataset.event && n.value > 0) {
      const d = new Date(f.dataset.event + "T12:00");
      d.setDate(d.getDate() + n.value * (q("[name=rel_unit]").value === "weeks" ? 7 : 1) * (q("[name=rel_dir]").value === "before" ? -1 : 1));
      t = d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
    }
    const live = q(".duelive");  // "=" is read out as "equals": the words go to screen readers
    live.replaceChildren(...(t ? [Object.assign(document.createElement("span"), { textContent: "= " + t, ariaHidden: "true" }),
      Object.assign(document.createElement("span"), { className: "vh", textContent: "That is " + t })] : []));
  });
}
document.addEventListener("input", (e) => {
  const f = e.target.closest?.(".duechoice");
  if (!f) return;
  if (e.target.name === "due") f.querySelector("[value=date]").checked = true;
  else if (/^rel_/.test(e.target.name)) f.querySelector("[value=rel]").checked = true;
  dueChoices(f.parentNode);
});
dueChoices();
