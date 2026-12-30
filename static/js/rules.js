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

const mentionMenu = document.getElementById("mention-menu");
if (mentionMenu) setupMentions(mentionMenu);

function indentRules(field, remove) {
  const { value, selectionStart: start, selectionEnd: end, selectionDirection } = field;
  if (!remove && start === end) {
    field.setRangeText("  ", start, end, "end");
    return;
  }

  const from = value.slice(0, start).lastIndexOf("\n") + 1;
  // Выделение до начала следующей строки не затрагивает её.
  const last = end > start && value[end - 1] === "\n" ? end - 1 : end;
  const newline = value.indexOf("\n", last);
  const to = newline === -1 ? value.length : newline;
  const block = value.slice(from, to);
  const updated = remove ? block.replace(/^(?:\t| {1,2})/gm, "") : block.replace(/^/gm, "  ");
  if (block === updated) return;
  const firstDelta = remove ? -block.match(/^(?:\t| {0,2})/)[0].length : 2;
  field.setRangeText(updated, from, to);
  field.setSelectionRange(
    Math.max(from, start + firstDelta),
    Math.max(from, end + updated.length - block.length),
    selectionDirection,
  );
}

function setupMentions(menu) {
  const field = menu.previousElementSibling;
  field.setAttribute("aria-controls", menu.id);
  field.setAttribute("aria-autocomplete", "list");
  let timer, request, start, end, selected;

  function close() {
    clearTimeout(timer);
    request?.abort();
    menu.hidden = true;
    menu.replaceChildren();
    field.removeAttribute("aria-activedescendant");
  }

  function show() {
    // Копия с теми же переносами даёт позицию строки курсора в длинном тексте.
    const mirror = document.createElement("div");
    const style = getComputedStyle(field);
    Object.assign(mirror.style, {
      position: "absolute", visibility: "hidden", whiteSpace: "pre-wrap",
      overflowWrap: "break-word", font: style.font, width: field.clientWidth + "px",
      boxSizing: "border-box", padding: style.padding,
    });
    mirror.textContent = field.value.slice(0, end) + "\u200b";
    field.after(mirror);
    const bottom = mirror.offsetHeight - parseFloat(style.paddingBottom) - field.scrollTop;
    mirror.remove();
    menu.hidden = false;
    const above = field.getBoundingClientRect().top + bottom + menu.offsetHeight + 10 > window.innerHeight;
    menu.style.top = (above && bottom > menu.offsetHeight + 32
      ? bottom - menu.offsetHeight - 32 : bottom + 10) + "px";
  }

  function select(index) {
    const options = menu.children;
    selected = (index + options.length) % options.length;
    for (const option of options) {
      option.setAttribute("aria-selected", String(option === options[selected]));
    }
    field.setAttribute("aria-activedescendant", options[selected].id);
    options[selected].scrollIntoView({ block: "nearest" });
  }

  function choose(id) {
    field.setRangeText("@{" + id + "}", start, end, "end");
    close();
    field.focus();
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }

  async function search(query, signal) {
    try {
      const url = new URL(menu.dataset.url, location.origin);
      url.searchParams.set("q", query);
      const response = await fetch(url, { signal });
      const data = await response.json();
      if (signal.aborted) return;
      if (!response.ok || !data.results.length) {
        menu.textContent = data.error || menu.dataset.empty;
        show();
        return;
      }
      for (const user of data.results) {
        const option = document.createElement("button");
        option.type = "button";
        option.tabIndex = -1;
        option.id = "mention-" + user.id;
        option.setAttribute("role", "option");
        option.textContent = "\u2068" + user.name + "\u2069 | №" + user.id +
          (user.nickname ? " · " + user.nickname : "");
        option.addEventListener("mousedown", event => event.preventDefault());
        option.addEventListener("click", () => choose(user.id));
        menu.append(option);
      }
      show();
      select(0);
    } catch {
      if (!signal.aborted) {
        menu.textContent = menu.dataset.error;
        show();
      }
    }
  }

  field.addEventListener("input", event => {
    close();
    if (event.isComposing || field.selectionStart !== field.selectionEnd) return;
    end = field.selectionStart;
    const match = field.value.slice(0, end).match(/(?:^|[\s(*_~|>])@([^@{}\n]{1,100})$/u);
    if (!match || !match[1].trim()) return;
    start = end - match[1].length - 1;
    request = new AbortController();
    timer = setTimeout(() => search(match[1], request.signal), 450);
  });

  let escapePressed = false;
  field.addEventListener("keydown", event => {
    const leave = escapePressed;
    escapePressed = event.key === "Escape";
    if (event.key === "Tab" && !leave && !event.ctrlKey && !event.altKey && !event.metaKey) {
      event.preventDefault();
      close();
      indentRules(field, event.shiftKey);
      return;
    }
    if (!menu.hidden && menu.children.length && ["ArrowUp", "ArrowDown", "Enter"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "Enter") menu.children[selected].click();
      else select(selected + (event.key === "ArrowDown" ? 1 : -1));
    } else if (["Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      close();
    }
  });
  field.addEventListener("pointerdown", close);
  field.addEventListener("scroll", close);
  field.addEventListener("blur", event => {
    escapePressed = false;
    if (!menu.contains(event.relatedTarget)) close();
  });
}

for (const button of document.querySelectorAll(".rules-copy")) {
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(button.dataset.discord);
      const message = document.createElement("div");
      message.className = "message message--success";
      message.setAttribute("role", "status");
      message.textContent = button.dataset.done;
      document.getElementById("messages").append(message);
      setTimeout(() => message.remove(), 5000);
    } catch {
      const field = document.createElement("input");
      field.className = "rules-copy-fallback";
      field.readOnly = true;
      field.value = button.dataset.discord;
      field.setAttribute("aria-label", button.dataset.manual);
      button.after(field);
      field.select();
      field.addEventListener("blur", () => field.remove(), { once: true });
    }
  });
}
