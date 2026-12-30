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

document.addEventListener("eventStatuses", (event) => {
  const submitted = event.target.closest("form.event-status");
  for (const [id, [value, label]] of Object.entries(event.detail.statuses)) {
    const target = document.getElementById(id);
    if (!target) continue;
    if (!target.matches(".status-menu")) {
      if (target.textContent !== label) target.textContent = label;
      continue;
    }
    const toggle = target.previousElementSibling;
    const caption = toggle.querySelector("span");
    if (submitted?.contains(target)) target.hidePopover();
    if (caption.textContent === label) continue;
    toggle.ariaLabel = toggle.ariaLabel.slice(0, -caption.textContent.length) + label;
    caption.textContent = label;
    for (const button of target.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.value === value));
    }
    if (target.matches(":popover-open")) positionActionMenu();
  }
});
