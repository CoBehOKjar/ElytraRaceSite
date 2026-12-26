(() => {
  const rows = document.getElementById("points-rows");
  const total = document.getElementById("id_points-TOTAL_FORMS");
  const template = document.getElementById("points-template");

  const add = document.getElementById("add-place");

  rows.addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-place]");
    if (!button) return;
    const row = button.closest(".points-row");
    const deletion = row.querySelector('input[name$="-DELETE"]');
    deletion.value = "on";
    row.replaceWith(deletion);
    add.focus({ preventScroll: true });
  });

  add.addEventListener("click", () => {
    const row = template.content.cloneNode(true);
    for (const element of row.querySelectorAll("input, label[for]")) {
      for (const attr of ["id", "name", "for"]) {
        if (element.hasAttribute(attr)) {
          element.setAttribute(attr, element.getAttribute(attr).replace("__prefix__", total.value));
        }
      }
    }
    rows.append(row);
    total.value = Number(total.value) + 1;
    rows.lastElementChild.querySelector("input").focus();
  });
})();
