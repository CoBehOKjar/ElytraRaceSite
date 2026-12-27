// HTMX заменяет меню вместе с таблицей.
document.addEventListener("click", async (event) => {
  const menu = event.target.closest(".csv-menu");
  if (!menu) return;
  const link = menu.querySelector("a[download]");
  if (event.target === link) {
    menu.hidePopover();
    return;
  }
  const button = event.target.closest("[data-copy-csv]");
  if (!button) return;
  const status = menu.querySelector('[role="status"]');
  const field = menu.querySelector("textarea");
  field.parentElement.hidden = true;
  status.textContent = "";
  button.disabled = true;
  try {
    const response = await fetch(link.href);
    if (!response.ok || !response.headers.get("Content-Type")?.startsWith("text/csv")) {
      throw new Error();
    }
    const csv = await response.text();
    if (!menu.matches(":popover-open")) return;
    try {
      await navigator.clipboard.writeText(csv);
      status.textContent = button.dataset.done;
    } catch {
      field.value = csv;
      field.parentElement.hidden = false;
      field.select();
    }
  } catch {
    status.textContent = button.dataset.error;
  } finally {
    button.disabled = false;
  }
});

document.addEventListener("toggle", (event) => {
  if (event.newState !== "closed" || !event.target.matches(".csv-menu")) return;
  event.target.querySelector('[role="status"]').textContent = "";
  event.target.querySelector("label").hidden = true;
}, true);
