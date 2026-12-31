(() => {
  const panel = document.querySelector(".hero-scratch");
  const canvas = panel.querySelector("canvas");
  const logo = document.querySelector(".hero-logo img");
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  // Рисунок хранится в координатах фотографии и масштабируется вместе с логотипом.
  function align() {
    const base = logo.getBoundingClientRect();
    const area = panel.getBoundingClientRect();
    const scale = base.width / 2048;
    canvas.style.left = `${base.left - area.left - 455 * scale}px`;
    canvas.style.top = `${base.top - area.top + 30 * scale}px`;
    canvas.style.width = `${canvas.width * scale}px`;
    canvas.style.height = `${canvas.height * scale}px`;
  }

  const photo = new Image();
  photo.onload = () => {
    ctx.strokeStyle = ctx.createPattern(photo, "no-repeat");
    ctx.lineJoin = ctx.lineCap = "round";
    align();
    const observer = new ResizeObserver(align);
    observer.observe(logo);
    observer.observe(panel);
    panel.classList.add("is-ready");
  };
  photo.src = canvas.dataset.image;

  let pointer = null;
  let previous = null;
  function reveal(event) {
    const rect = canvas.getBoundingClientRect();
    const scale = canvas.width / rect.width;
    const x = (event.clientX - rect.left) * scale;
    const y = (event.clientY - rect.top) * scale;
    ctx.lineWidth = (event.pointerType === "touch" ? 56 : 42) * scale;
    ctx.beginPath();
    ctx.moveTo(previous?.x ?? x, previous?.y ?? y);
    ctx.lineTo(x, y);
    ctx.stroke();
    previous = { x, y };
  }

  panel.addEventListener("pointerdown", (event) => {
    if (pointer !== null || event.button !== 0 || !event.isPrimary) return;
    pointer = event.pointerId;
    panel.setPointerCapture(pointer);
    reveal(event);
  });
  panel.addEventListener("pointermove", (event) => {
    if (event.pointerId === pointer && event.buttons & 1) reveal(event);
  });
  panel.addEventListener("lostpointercapture", (event) => {
    if (event.pointerId !== pointer) return;
    pointer = null;
    previous = null;
  });
})();
