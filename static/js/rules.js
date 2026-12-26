for (const spoiler of document.querySelectorAll(".rules-spoiler")) {
  const { show, hide } = spoiler.closest(".rules-body").dataset;
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "spoiler-toggle";
  toggle.textContent = show;
  toggle.setAttribute("aria-expanded", "false");
  spoiler.hidden = true;
  spoiler.before(toggle);
  toggle.addEventListener("click", () => {
    spoiler.hidden = !spoiler.hidden;
    toggle.textContent = spoiler.hidden ? show : hide;
    toggle.setAttribute("aria-expanded", String(!spoiler.hidden));
  });
}
