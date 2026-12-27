(() => {
  const hint = document.currentScript.dataset.hint;
  const max = 1200;

  for (const table of document.querySelectorAll("table[data-columns]")) {
    const key = "elytra:columns:" + table.dataset.columns;
    const headers = Array.from(table.tHead.rows[0].cells);
    const panel = table.parentElement;
    const widths = new Map();
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      if (Array.isArray(saved)) {
        headers.forEach((_, i) => {
          if (Number.isFinite(saved[i])) widths.set(i, saved[i]);
        });
      }
    } catch { /* Без локального хранилища настройки действуют до перезагрузки. */ }

    function save() {
      try {
        localStorage.setItem(key, JSON.stringify(headers.map((_, i) => widths.get(i))));
      } catch { /* Хранилище недоступно. */ }
    }

    function layout() {
      const base = Math.max(180, panel.clientWidth / headers.length);
      let total = 0;
      headers.forEach((header, i) => {
        const handle = header.lastElementChild;
        const width = Math.min(max, Math.max(Number(handle.ariaValueMin), widths.get(i) ?? base));
        header.style.width = width + "px";
        handle.ariaValueNow = String(Math.round(width));
        total += width;
      });
      table.style.width = total + "px";
      table.dataset.sized = "";
    }

    headers.forEach((header, i) => {
      const handle = document.createElement("span");
      handle.className = "column-handle";
      handle.tabIndex = 0;
      handle.role = "separator";
      handle.ariaOrientation = "vertical";
      handle.ariaLabel = header.textContent.trim();
      handle.ariaValueMin = i === headers.length - 1 ? "180" : "100";
      handle.ariaValueMax = String(max);
      handle.title = hint;
      header.append(handle);

      function resize(value) {
        const min = Number(handle.ariaValueMin);
        widths.set(i, Math.max(min, Math.min(max, value)));
        layout();
      }

      function reset() {
        widths.delete(i);
        layout();
        save();
      }

      let start;
      handle.addEventListener("pointerdown", event => {
        if (event.button !== 0 || !event.isPrimary) return;
        start = event.clientX - header.getBoundingClientRect().width;
        handle.setPointerCapture(event.pointerId);
      });
      handle.addEventListener("pointermove", event => {
        if (handle.hasPointerCapture(event.pointerId)) resize(event.clientX - start);
      });
      handle.addEventListener("lostpointercapture", save);
      handle.addEventListener("dblclick", reset);
      handle.addEventListener("keydown", event => {
        if (event.key === "Enter") return reset();
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        resize(Number(handle.ariaValueNow) + (event.key === "ArrowRight" ? 10 : -10));
        save();
      });
    });
    layout();
    new ResizeObserver(layout).observe(panel);
  }
})();
