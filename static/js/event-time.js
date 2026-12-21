(() => {
  const { url, zone, csrf, msk } = document.currentScript.dataset;
  const moscow = "Europe/Moscow";
  let browserZone;
  try {
    browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  } catch {
    // Без Intl остаётся время, отрисованное сервером.
    return;
  }

  if (url && browserZone && browserZone !== zone) {
    fetch(url, {
      method: "POST",
      headers: { "X-CSRFToken": csrf },
      body: new URLSearchParams({ timezone: browserZone }),
    }).catch(() => {
      // При следующем открытии страницы повторим попытку.
    });
  }

  const formatter = (timeZone) => new Intl.DateTimeFormat("en-GB", {
    timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const localZone = browserZone || zone || moscow;
  const localDate = new Intl.DateTimeFormat("ru-RU", { timeZone: localZone });
  const localTime = formatter(localZone);
  const moscowTime = formatter(moscow);

  function render(element) {
    const date = element.hasAttribute("data-live")
      ? new Date()
      : new Date(Number(element.dataset.timestamp) * 1000);
    if (!Number.isFinite(date.getTime())) return;
    element.dateTime = date.toISOString();
    element.textContent = localZone === moscow
      ? moscowTime.format(date)
      : `${localTime.format(date)} (${moscowTime.format(date)} ${msk})`;
  }

  const selector = "time[data-timestamp]";
  function refresh(root) {
    root.querySelectorAll("[data-event-date]").forEach((element) => {
      element.textContent = localDate.format(Number(element.dataset.eventDate) * 1000);
    });
    if (root.matches(selector)) render(root);
    root.querySelectorAll(selector).forEach(render);
  }
  refresh(document.body);
  document.addEventListener("htmx:load", (event) => refresh(event.detail.elt));

  function tick() {
    document.querySelectorAll("time[data-live]").forEach(render);
    setTimeout(tick, 60000 - Date.now() % 60000);
  }
  if (document.querySelector("time[data-live]")) tick();
})();
