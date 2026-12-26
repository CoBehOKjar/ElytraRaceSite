(() => {
  const panel = document.getElementById("profile-bans");
  const button = document.querySelector('button[popovertarget="profile-bans"]');
  const clock = document.getElementById("ban-clock");
  const start = Date.now();

  // Считаем от серверного остатка, чтобы не зависеть от настройки часов игрока.
  function tick() {
    const elapsed = Math.floor((Date.now() - start) / 1000);
    let remaining = 0;
    for (const entry of panel.querySelectorAll("[data-ban-remaining]")) {
      const seconds = Number(entry.dataset.banRemaining) - elapsed;
      if (seconds <= 0) entry.remove();
      else remaining = Math.max(remaining, seconds);
    }
    if (!remaining) {
      panel.remove();
      button.remove();
      return;
    }
    clock.textContent = [
      Math.floor(remaining / 3600),
      Math.floor(remaining / 60) % 60,
      remaining % 60,
    ].map(n => String(n).padStart(2, "0")).join(":");
    setTimeout(tick, 1000);
  }
  tick();
})();
