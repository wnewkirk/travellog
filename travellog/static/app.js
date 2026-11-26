// Chip inputs: type a name (or pick from suggestions) and press Enter to add it.
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".chips").forEach(box => {
    const name = box.dataset.name;
    const entry = box.querySelector("input.entry");
    const add = (val, cls) => {
      val = val.trim().replace(/\s+/g, " ");
      if (!val) return;
      const exists = [...box.querySelectorAll("input[type=hidden]")].some(h => h.value.toLowerCase() === val.toLowerCase());
      if (exists) return;
      const chip = document.createElement("span");
      chip.className = "chip" + (cls ? " " + cls : "");
      chip.textContent = val;
      const h = document.createElement("input");
      h.type = "hidden"; h.name = name; h.value = val;
      const x = document.createElement("button");
      x.type = "button"; x.textContent = "×"; x.title = "Remove";
      chip.append(h, x);
      box.insertBefore(chip, entry);
    };
    box.addEventListener("click", e => {
      if (e.target.tagName === "BUTTON" && e.target.closest(".chip")) e.target.closest(".chip").remove();
      else if (e.target === box) entry.focus();
    });
    entry.addEventListener("keydown", e => {
      if (e.key === "Enter") { e.preventDefault(); add(entry.value); entry.value = ""; }
      else if (e.key === "Backspace" && !entry.value) {
        const chips = box.querySelectorAll(".chip"); if (chips.length) chips[chips.length - 1].remove();
      }
    });
    // Picking from the suggestion list adds immediately.
    entry.addEventListener("input", e => {
      if (e.inputType === "insertReplacementText" || e.inputType === undefined) {
        const list = document.getElementById(entry.getAttribute("list"));
        if (list && [...list.options].some(o => o.value === entry.value)) { add(entry.value); entry.value = ""; }
      }
    });
    entry.form && entry.form.addEventListener("submit", () => { if (entry.value.trim()) { add(entry.value); entry.value = ""; } });
  });

  // Add a suggested name (from a scan) to the matching chip box.
  document.querySelectorAll("[data-add-chip]").forEach(btn => {
    btn.addEventListener("click", () => {
      const box = document.querySelector('.chips[data-name="' + btn.dataset.addChip + '"]');
      if (!box) return;
      const entry = box.querySelector("input.entry");
      entry.value = btn.dataset.value;
      entry.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
      btn.disabled = true;
    });
  });
  document.querySelectorAll("[data-fill]").forEach(btn => {
    btn.addEventListener("click", () => {
      const el = document.querySelector(btn.dataset.fill);
      if (el) { el.value = btn.dataset.value; el.focus(); }
    });
  });

  // Confirm before destructive actions.
  document.querySelectorAll("form[data-confirm]").forEach(f => {
    f.addEventListener("submit", e => { if (!window.confirm(f.dataset.confirm)) e.preventDefault(); });
  });

  // Refresh a page while text recognition is still running.
  const pending = document.querySelector("[data-wait-ocr]");
  if (pending) {
    const id = pending.dataset.waitOcr;
    const tick = () => fetch("/attachments/" + id + "/status").then(r => r.json()).then(j => {
      if (j.status !== "pending") location.reload(); else setTimeout(tick, 2500);
    }).catch(() => setTimeout(tick, 5000));
    setTimeout(tick, 2500);
  }
  const anyPending = document.querySelector("[data-reload-while-pending]");
  if (anyPending) setTimeout(() => location.reload(), 5000);
});

// Section menus: moving a file submits right away; "New section…" asks for a name.
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("select[data-move]").forEach(sel => {
    sel.addEventListener("change", () => {
      if (sel.value === "new") { location.href = sel.dataset.newUrl; return; }
      sel.form.submit();
    });
  });
  document.querySelectorAll("select[data-target-select]").forEach(sel => {
    const box = sel.parentElement.querySelector("[data-new-section]");
    const sync = () => { if (box) { box.style.display = sel.value === "new" ? "block" : "none"; if (sel.value === "new") box.focus(); } };
    sel.addEventListener("change", sync); sync();
  });
});
