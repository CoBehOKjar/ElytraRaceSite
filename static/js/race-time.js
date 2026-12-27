(() => {
  function formatDuration(digits, unit) {
    const total = Number(digits) * (unit.length === 1 ? 1000 : 1);
    if (total >= 100 * 60 * 1000) return digits + unit;
    const minutes = String(Math.floor(total / 60000)).padStart(2, "0");
    const seconds = String(Math.floor(total / 1000) % 60).padStart(2, "0");
    const ms = total % 1000;
    return minutes + ":" + seconds + (ms ? ":" + String(ms).padStart(3, "0") : "");
  }

  for (const field of document.querySelectorAll("[data-race-time]")) {
    // Для 430s убираем только те разделители, которые добавили при наборе цифр.
    let automatic = "";
    field.addEventListener("input", (event) => {
      if (event.isComposing) return;
      const cursor = field.selectionStart;
      const value = field.value.replace(/[.,]/g, ":");
      if (value !== field.value) {
        field.value = value;
        field.setSelectionRange(cursor, cursor);
      }
      if (cursor !== value.length) {
        automatic = "";
        return;
      }

      if (event.inputType?.startsWith("delete") && automatic.startsWith(value)) {
        automatic = value;
      }
      const raw = automatic && value.startsWith(automatic)
        ? automatic.replaceAll(":", "") + value.slice(automatic.length)
        : value;
      const duration = /^(\d{1,7})(ms|мс|s|с)$/i.exec(raw.trim());
      if (duration) {
        field.value = formatDuration(duration[1], duration[2]);
        automatic = "";
        return;
      }
      if (/^\d+[mм]$/i.test(raw)) return;

      const compact = /^(\d{2})(\d{1,2})(?::?(\d{1,3}))?$/.exec(value);
      const separated = /^(\d{1,2}):(\d{2})(\d{1,3})$/.exec(value);
      const parts = compact || separated;
      if (parts) {
        field.value = parts[1] + ":" + parts[2] + (parts[3] ? ":" + parts[3] : "");
      }
      automatic = /^\d+$/.test(raw) ? field.value : "";
    });
  }
})();
