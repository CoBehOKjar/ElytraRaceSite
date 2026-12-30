for (const button of document.querySelectorAll(".site-footer [data-flash]")) {
  button.addEventListener("click", () => {
    const messages = document.getElementById("messages");
    const flash = document.createElement("div");
    flash.className = "message message--info";
    flash.id = "footer-flash";
    flash.setAttribute("role", "status");
    flash.textContent = button.dataset.flash;
    messages.querySelector("#footer-flash")?.remove();
    messages.append(flash);
    flash.addEventListener("animationend", () => flash.remove(), { once: true });
  });
}
