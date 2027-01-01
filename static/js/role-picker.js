const usersTable = document.querySelector(".registered-users");
usersTable?.addEventListener("scroll", positionActionMenu, { passive: true });
usersTable?.addEventListener("click", async (event) => {
  const button = event.target.closest(".role-identity button");
  if (!button) return;
  const message = document.createElement("div");
  message.setAttribute("role", "status");
  try {
    await navigator.clipboard.writeText(button.textContent);
    message.className = "message message--success";
    message.textContent = usersTable.dataset.done;
  } catch {
    const range = document.createRange();
    range.selectNodeContents(button);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    message.className = "message message--info";
    message.textContent = usersTable.dataset.manual;
  }
  document.getElementById("messages").replaceChildren(message);
  setTimeout(() => message.remove(), 5000);
});
