// Сворачиваем подписи справа налево, пока весь ряд не поместится в карточку.
function fitTeamActions(row) {
  const buttons = [...row.querySelectorAll(":scope > .btn, :scope > details > summary")];
  if (buttons.length < 2) return;
  for (const button of buttons) button.classList.remove("icon-only");

  const first = buttons[0];
  const last = buttons.at(-1);
  for (const button of buttons.reverse()) {
    if (last.getBoundingClientRect().top === first.getBoundingClientRect().top) break;
    if (!button.querySelector("svg")) continue;
    button.classList.add("icon-only");
  }
}

const actionObserver = new ResizeObserver(entries => {
  for (const { target } of entries) fitTeamActions(target);
});
document.addEventListener("htmx:load", (event) => {
  for (const row of event.detail.elt.querySelectorAll(".team-actions")) actionObserver.observe(row);
});
document.addEventListener("htmx:beforeCleanupElement", (event) => {
  const row = event.detail.elt;
  if (row.matches(".team-actions")) actionObserver.unobserve(row);
});
document.fonts.ready.then(() => document.querySelectorAll(".team-actions").forEach(fitTeamActions));
