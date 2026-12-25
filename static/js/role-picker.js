for (const picker of document.querySelectorAll(".role-picker")) {
  const close = () => {
    picker.open = false;
    picker.querySelector("summary").focus();
  };
  picker.addEventListener("change", (event) => {
    picker.querySelector("[data-selection]").textContent = event.target.labels[0].textContent.trim();
  });
  picker.addEventListener("click", (event) => {
    if (event.target.matches("input") && event.detail) close();
  });
  picker.addEventListener("keydown", (event) => {
    if (picker.open && (event.key === "Escape" || event.key === "Enter")) {
      event.preventDefault();
      close();
    }
  });
  picker.addEventListener("focusout", (event) => {
    if (!picker.contains(event.relatedTarget)) picker.open = false;
  });
}
