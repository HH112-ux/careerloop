document.querySelector("[data-probe]")?.addEventListener("submit", (event) => {
  if (event.submitter?.value === "test") {
    event.submitter.textContent = "正在测试连接…";
    event.submitter.setAttribute("aria-busy", "true");
  }
});
