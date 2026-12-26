(() => {
  const expired = document.currentScript.dataset.expired;
  const start = Date.now();

  function tick() {
    const elapsed = Math.floor((Date.now() - start) / 1000);
    const clocks = document.querySelectorAll("#bans [data-seconds]");
    for (const clock of clocks) {
      const remaining = Number(clock.dataset.seconds) - elapsed;
      if (remaining <= 0) {
        clock.textContent = expired;
        delete clock.dataset.seconds;
        document.querySelectorAll(`[data-unban="${clock.dataset.banId}"]`).forEach(form => form.remove());
        continue;
      }
      clock.textContent = [
        Math.floor(remaining / 3600),
        Math.floor(remaining / 60) % 60,
        remaining % 60,
      ].map(n => String(n).padStart(2, "0")).join(":");
    }
    if (clocks.length) setTimeout(tick, 1000);
  }
  tick();
})();
