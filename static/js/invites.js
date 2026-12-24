document.querySelectorAll(".invite-actions [data-copy]").forEach((button) => {
  const input = document.getElementById(button.dataset.copy);
  const label = button.querySelector("span");
  const original = label.textContent;
  let timer;
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(input.value);
      label.textContent = button.dataset.done;
    } catch {
      input.select();
      label.textContent = button.dataset.manual;
    }
    clearTimeout(timer);
    timer = setTimeout(() => { label.textContent = original; }, 2500);
  });
});
