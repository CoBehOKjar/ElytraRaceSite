// Проверяем и перед заменой блока: пользователь может открыть меню во время запроса.
for (const eventName of ["htmx:beforeRequest", "htmx:beforeSwap"]) {
  document.addEventListener(eventName, (event) => {
    const target = event.detail.target;
    if (!target?.matches(".race-results, .season-results, .season-teams")) return;
    // Статусы приходят в заголовке даже при запрете замены открытой формы.
    if (eventName === "htmx:beforeRequest" && target.matches(".race-results, .season-teams")) return;
    if (target.dataset.dragging || target.querySelector(":popover-open, dialog[open], details[open]:not(.standings-toggle), input:focus")
        || [...target.querySelectorAll('input[name="code"]')].some(field => field.value)) {
      event.preventDefault();
    }
  });
}
