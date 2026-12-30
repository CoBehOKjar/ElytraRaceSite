document.addEventListener("click", (event) => {
  if (event.target.closest("[data-cancel-reminder]")) {
    event.target.closest("dialog").close();
    return;
  }
  const button = event.target.closest("[data-custom-reminder]");
  if (!button) return;
  const menu = button.closest("details");
  menu.open = false;
  menu.querySelector("summary").focus();
  const dialog = document.getElementById("reminder-dialog");
  dialog.querySelector("form").reset();
  dialog.showModal();
  dialog.querySelector("input[name=reminder]").select();
});

document.addEventListener("input", (event) => {
  const field = event.target;
  if (!field.matches("#reminder-dialog input[name=reminder]") || event.isComposing) return;
  if (field.selectionStart === field.value.length && /^[0-9]{3,4}$/.test(field.value)) {
    field.value = field.value.slice(0, 2) + ":" + field.value.slice(2);
  }
});
