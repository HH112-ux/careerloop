document.querySelector("[data-probe]")?.addEventListener("submit", (event) => {
  if (event.submitter?.value === "test") {
    event.submitter.textContent = "正在测试连接…";
    event.submitter.setAttribute("aria-busy", "true");
  }
});

const conditions = document.querySelector("[data-conditions]");
if (conditions) {
  const updateSummary = () => {
    conditions.querySelector("[data-no-hard]").hidden = [...conditions.querySelectorAll(".rule")]
      .some(row => {
        const level = row.querySelector("[name$='_level']");
        return Boolean(level && row.querySelector("input,select").value && level.value === "hard");
      });
  };
  conditions.addEventListener("input", updateSummary);
  updateSummary();
}
