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
const actionRows = document.querySelectorAll(".team-actions");
for (const row of actionRows) actionObserver.observe(row);
document.fonts.ready.then(() => actionRows.forEach(fitTeamActions));
