document.addEventListener("DOMContentLoaded", function () {
  const forms = Array.from(document.querySelectorAll("form.proposal-edit, form[data-final]"));
  function dirty(form) {
    const area = form.querySelector("textarea");
    const saved = form.querySelector("#saved")?.textContent ?? area.defaultValue;
    return area.value !== saved;
  }
  function update(form) {
    const changed = dirty(form);
    form.classList.toggle("dirty", changed);
    form.querySelector(".dirty-note").hidden = !changed;
    form.querySelectorAll("[data-clean]").forEach(button => { button.disabled = changed; });
  }
  forms.forEach(form => {
    update(form);
    form.addEventListener("input", () => update(form));
  });
  let saving = false;
  window.addEventListener("pageshow", () => {
    saving = false;
    forms.forEach(update);
  });
  window.addEventListener("beforeunload", event => {
    if (saving || !forms.some(dirty)) return;
    event.preventDefault();
    event.returnValue = "";
  });
  document.addEventListener("submit", event => {
    const other = forms.find(form => form !== event.target && dirty(form));
    if (other || (event.submitter?.hasAttribute("data-clean") && dirty(event.target))) {
      event.preventDefault();
      (other || event.target).querySelector("textarea").focus();
      return;
    }
    saving = forms.includes(event.target) && dirty(event.target);
  });
  document.querySelector("[data-review]")?.addEventListener("click", event => {
    const unsaved = forms.find(dirty);
    if (unsaved) {
      event.preventDefault();
      unsaved.querySelector("textarea").focus();
    }
  });
});
