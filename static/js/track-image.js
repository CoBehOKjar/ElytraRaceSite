(() => {
  const field = document.querySelector(".track-field");
  const file = field.querySelector('input[type="file"]');
  const remove = field.querySelector('input[type="checkbox"]');
  const output = field.querySelector("output");

  file.addEventListener("change", () => {
    output.textContent = file.files[0]?.name || "";
    if (remove && file.files.length) remove.checked = false;
  });
  remove?.addEventListener("change", () => {
    if (remove.checked) {
      file.value = "";
      output.textContent = "";
    }
  });
})();
