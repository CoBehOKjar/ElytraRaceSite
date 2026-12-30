(() => {
  const config = document.currentScript.dataset;
  const counter = document.getElementById("notification-count");
  if (!counter) return;
  const key = "elytrarace:notifications:" + config.owner;
  const tabs = typeof BroadcastChannel === "function" ? new BroadcastChannel(key) : null;
  let latest = Number(counter.dataset.latest);
  let site = counter.dataset.channel === "site";
  const sound = new Audio();
  sound.preload = "none";
  sound.src = config.sound;

  function permission() {
    return window.isSecureContext && typeof window.Notification === "function"
      && typeof Notification.requestPermission === "function"
      ? Notification.permission : "unavailable";
  }

  const panel = document.querySelector(".browser-notifications");
  const desktop = panel.querySelector("#desktop-alerts");
  const volume = panel.querySelector("#alert-volume");
  const output = panel.querySelector("output");

  function load(name, fallback) {
    try {
      return localStorage.getItem(key + ":" + name) ?? fallback;
    } catch {
      return fallback;
    }
  }

  function save(name, value) {
    try {
      localStorage.setItem(key + ":" + name, value);
    } catch { /* Настройки действуют до перезагрузки вкладки. */ }
  }

  let enabled = load("desktop", "on") === "on";
  let blocked = ["disallowed", "allowed-muted"].includes(navigator.getAutoplayPolicy?.(sound));
  let requesting = false;

  function setBlocked(input, disabled) {
    const row = input.closest(".alert-setting");
    input.disabled = disabled;
    if (disabled) {
      row.tabIndex = 0;
      row.setAttribute("aria-describedby", row.querySelector(".alert-hint").id);
    } else {
      row.removeAttribute("tabindex");
      row.removeAttribute("aria-describedby");
    }
  }

  function updateSettings() {
    panel.hidden = !site;
    const state = permission();
    const hint = panel.querySelector("#desktop-hint");
    hint.textContent = hint.dataset[state] || "";
    desktop.checked = state === "granted" && enabled;
    setBlocked(desktop, state === "denied" || state === "unavailable");
    setBlocked(volume, blocked);
  }

  function setVolume(value) {
    volume.value = value;
    output.value = volume.value + "%";
    volume.style.setProperty("--volume", output.value);
    sound.volume = volume.valueAsNumber / 100;
    if (!sound.volume) sound.pause();
  }

  volume.addEventListener("input", () => {
    setVolume(volume.value);
    save("volume", volume.value);
  });
  setVolume(load("volume", "100"));

  desktop.addEventListener("change", async () => {
    if (!site || requesting) return;
    const checked = desktop.checked;
    requesting = true;
    try {
      if (checked && permission() === "default") await Notification.requestPermission();
      enabled = checked && permission() === "granted";
      save("desktop", enabled ? "on" : "off");
    } catch {
      enabled = false;
    } finally {
      requesting = false;
      updateSettings();
    }
  });

  // Когда автозапуск запрещён, повторяем проверку при следующем действии пользователя.
  async function retrySound(event) {
    if (!site || !blocked || !event.isTrusted) return;
    try {
      await sound.play();
      sound.pause();
      sound.currentTime = 0;
      blocked = false;
      updateSettings();
    } catch { /* Браузер по-прежнему запрещает воспроизведение. */ }
  }
  document.addEventListener("click", retrySound, true);
  document.addEventListener("keydown", retrySound, true);
  window.addEventListener("storage", (event) => {
    if (event.key === key + ":volume") setVolume(event.newValue ?? "100");
    if (event.key === key + ":desktop") {
      enabled = event.newValue !== "off";
      updateSettings();
    }
  });
  updateSettings();
  window.addEventListener("focus", updateSettings);
  document.getElementById("notification-popup").addEventListener("toggle", updateSettings);

  document.addEventListener("htmx:configRequest", (event) => {
    const { elt, headers } = event.detail;
    if (!elt.matches("#notification-count, #notification-popup")) return;
    headers["X-Notification-Owner"] = config.owner;
    if (elt.id === "notification-count" && enabled && permission() === "granted") {
      headers["X-Notification-After"] = String(latest);
    }
  });

  function announce(alerts) {
    if (!site) return;
    let seen = 0;
    try {
      seen = Number(localStorage.getItem(key));
    } catch { /* Хранилище отключено. */ }
    const fresh = alerts.filter(item => item.id > seen);
    if (!fresh.length) return;
    try {
      localStorage.setItem(key, String(fresh.at(-1).id));
    } catch { /* В этой вкладке повторы исключает счётчик. */ }

    if (sound.volume > 0 && !blocked) {
      sound.currentTime = 0;
      sound.play().catch(error => {
        if (error.name === "NotAllowedError") {
          blocked = true;
          updateSettings();
        }
      });
    }
    if (document.hasFocus() || !enabled || permission() !== "granted") return;
    for (const item of fresh) {
      if (!item.text) continue;
      try {
        const notice = new Notification("ElytraRace", {
          body: item.text, icon: config.icon, tag: key + ":" + item.id, silent: true,
        });
        notice.onclick = () => {
          notice.close();
          window.focus();
          location.assign(config.profile);
        };
      } catch {
        // Некоторые мобильные браузеры поддерживают только уведомления через Service Worker.
        break;
      }
    }
  }

  function deliver(alerts) {
    if (navigator.locks) {
      navigator.locks.request(key, () => announce(alerts));
    } else {
      announce(alerts);
    }
  }

  // Активная вкладка обрабатывает пакет первой, чтобы не показывать его поверх сайта.
  tabs?.addEventListener("message", ({ data }) => {
    if ("site" in data) {
      site = data.site;
      updateSettings();
    }
    if (data.alerts && document.hasFocus()) deliver(data.alerts);
  });

  document.addEventListener("htmx:load", (event) => {
    const node = event.detail.elt;
    if (node.id === "notification-settings") {
      site = node.dataset.channel === "site";
      tabs?.postMessage({ site });
      updateSettings();
    }
    if (node.id !== "notification-count") return;
    site = node.dataset.channel === "site";
    updateSettings();
    if (!node.hasAttribute("data-poll")) return;
    const previous = latest;
    latest = Math.max(latest, Number(node.dataset.latest));
    if (!site || latest === previous) return;
    // Без разрешения на системные уведомления для звука достаточно номера сообщения.
    const alerts = node.dataset.alerts
      ? JSON.parse(node.dataset.alerts).filter(item => item.id > previous)
      : [{ id: latest }];
    node.removeAttribute("data-alerts");
    if (!alerts.length) return;
    if (tabs && !document.hasFocus()) {
      tabs.postMessage({ alerts });
      setTimeout(() => deliver(alerts), 150);
    } else {
      deliver(alerts);
    }
  });
})();
