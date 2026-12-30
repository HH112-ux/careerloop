document.addEventListener("DOMContentLoaded", function () {
  let dirty = false;
  document.querySelectorAll("form.proposal-edit").forEach(function (form) {
    const textarea = form.querySelector("textarea");
    const note = form.querySelector(".dirty-note");
    if (!textarea) return;
    const saved = textarea.defaultValue;
    textarea.addEventListener("input", function () {
      const changed = textarea.value !== saved;
      form.classList.toggle("dirty", changed);
      if (note) note.hidden = !changed;
      if (changed) dirty = true;
    });
  });
  window.addEventListener("beforeunload", function (event) {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      dirty = false;
    });
  });
});
