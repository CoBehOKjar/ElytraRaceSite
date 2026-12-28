// Не оставляем секрет на странице при возврате через историю браузера.
window.addEventListener("pagehide", () => {
  const field = document.getElementById("api-secret");
  field.value = "";
  field.removeAttribute("value");
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.replace(document.querySelector(".invite-actions a").href);
});
