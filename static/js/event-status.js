function positionActionMenu() {
  const menu = document.querySelector(".status-menu:popover-open, .member-actions:popover-open");
  if (!menu) return;
  const button = menu.previousElementSibling.getBoundingClientRect();
  const width = document.documentElement.clientWidth;
  const height = document.documentElement.clientHeight;
  const below = button.bottom + 10;
  const above = button.top - menu.offsetHeight - 10;
  const top = below + menu.offsetHeight <= height - 12 ? below : above;
  const left = menu.classList.contains("member-actions") ? button.right - menu.offsetWidth : button.left;
  menu.style.margin = "0";
  menu.style.inset = "auto";
  menu.style.left = Math.max(12, Math.min(left, width - menu.offsetWidth - 12)) + "px";
  menu.style.top = Math.max(12, Math.min(top, height - menu.offsetHeight - 12)) + "px";
}

window.addEventListener("resize", positionActionMenu);
window.addEventListener("scroll", positionActionMenu, { passive: true });

document.addEventListener("toggle", (event) => {
  if (event.target.matches(".status-menu, .member-actions")) positionActionMenu();
}, true);

for (const form of document.querySelectorAll(".event-status")) {
  const menu = form.querySelector(".status-menu");
  const items = Array.from(menu.querySelectorAll("button"));
  form.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const index = items.indexOf(event.target);
    if (index === -1) {
      menu.showPopover({ source: form.querySelector(".status-toggle") });
      menu.querySelector('[aria-pressed="true"]').focus();
      return;
    }
    const step = event.key === "ArrowDown" ? 1 : -1;
    items[(index + step + items.length) % items.length].focus();
  });
}
