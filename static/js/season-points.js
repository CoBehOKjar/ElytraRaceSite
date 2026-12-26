(() => {
  const rows = document.getElementById("points-rows");
  const total = document.getElementById("id_points-TOTAL_FORMS");
  const template = document.getElementById("points-template");

  document.getElementById("add-place").addEventListener("click", () => {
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
