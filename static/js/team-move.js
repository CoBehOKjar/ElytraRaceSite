const moveDialog = document.querySelector(".move-dialog");
const moveForm = moveDialog.querySelector("form");
const destination = moveForm.elements.destination_id;
const question = moveForm.querySelector("[data-question]");
const submitMove = moveForm.querySelector('[type="submit"]');

function updateMoveQuestion() {
  question.hidden = !destination.value;
  submitMove.disabled = !destination.value;
  question.querySelector("[data-destination]").textContent = destination.selectedOptions[0].textContent;
}

function openMove(button, target = "") {
  const source = button.closest("[data-team-id]").dataset.teamId;
  button.closest(".member-actions").hidePopover();
  moveForm.action = button.dataset.url;
  for (const label of moveDialog.querySelectorAll("[data-player]")) {
    label.textContent = button.dataset.name;
  }
  for (const option of destination.options) {
    option.hidden = option.disabled = option.value === source;
    if (option.disabled) question.querySelector("[data-source]").textContent = option.textContent;
  }
  destination.value = target;
  destination.closest("label").hidden = Boolean(target);
  moveDialog.querySelector("[data-captain-warning]").hidden = button.dataset.captain !== "1";
  updateMoveQuestion();
  moveDialog.showModal();
}

destination.addEventListener("change", updateMoveQuestion);
moveDialog.querySelector("[data-cancel]").addEventListener("click", () => moveDialog.close());

let dragged;
function resetDrag() {
  dragged = null;
  document.querySelectorAll(".move-target").forEach(card => card.classList.remove("move-target"));
}

for (const button of document.querySelectorAll(".move-player")) {
  button.addEventListener("click", () => openMove(button));
  const row = button.closest("li");
  row.addEventListener("dragstart", event => {
    dragged = button;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", button.dataset.name);
  });
  row.addEventListener("dragend", resetDrag);
}

for (const card of document.querySelectorAll("[data-team-id]")) {
  card.addEventListener("dragover", event => {
    if (!dragged || card.contains(dragged)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    card.classList.add("move-target");
  });
  card.addEventListener("dragleave", event => {
    if (!card.contains(event.relatedTarget)) card.classList.remove("move-target");
  });
  card.addEventListener("drop", event => {
    if (!dragged || card.contains(dragged)) return;
    event.preventDefault();
    openMove(dragged, card.dataset.teamId);
    resetDrag();
  });
}
