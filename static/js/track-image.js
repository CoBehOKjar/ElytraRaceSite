(() => {
  const field = document.querySelector(".track-field");
  const zone = field.querySelector(".track-file");
  const file = field.querySelector('input[type="file"]');
  const link = field.querySelector('input[type="url"]');
  const remove = field.querySelector('input[type="checkbox"]');
  const output = field.querySelector("output");

  function clearFile() {
    file.value = "";
    output.textContent = "";
  }

  file.addEventListener("change", () => {
    output.textContent = file.files[0]?.name || "";
    if (!file.files.length) return;
    link.value = "";
    if (remove) remove.checked = false;
  });
  link.addEventListener("input", () => {
    if (!link.value.trim()) return;
    clearFile();
    if (remove) remove.checked = false;
  });
  remove?.addEventListener("change", () => {
    if (remove.checked) {
      clearFile();
      link.value = "";
    }
  });

  function selectImage(image) {
    const transfer = new DataTransfer();
    transfer.items.add(image);
    file.files = transfer.files;
    file.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("paste", (event) => {
    const image = Array.from(event.clipboardData?.files || []).find(
      (item) => item.type.startsWith("image/")
    );
    if (!image) return;
    event.preventDefault();
    selectImage(image);
  });

  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    zone.classList.add("is-dragging");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-dragging"));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("is-dragging");
    const data = event.dataTransfer;
    if (data.files.length) {
      selectImage(data.files[0]);
      return;
    }
    const url = data.getData("text/uri-list").split(/\r?\n/).find(line => /^https?:\/\//i.test(line))
      || data.getData("text/plain").trim();
    if (/^https?:\/\//i.test(url)) {
      link.value = url;
      link.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });
})();
