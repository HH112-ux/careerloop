/* CareerLoop progressive enhancement: no framework, works with server-rendered forms. */
(function () {
  "use strict";

  var doc = document;

  /* ---------- Mobile off-canvas navigation ---------- */
  var sidebar = doc.getElementById("app-nav");
  var toggle = doc.querySelector("[data-nav-toggle]");
  var backdrop = doc.querySelector("[data-nav-backdrop]");
  var closeBtn = doc.querySelector("[data-nav-close]");

  function setNav(open, restoreFocus) {
    if (!sidebar || !toggle) return;
    sidebar.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    doc.body.classList.toggle("nav-locked", open);
    if (backdrop) backdrop.hidden = !open;
    doc.querySelector(".app-main").inert = open;
    doc.querySelector(".skip-link").inert = open;
    if (open) {
      var first = sidebar.querySelector("a, button");
      if (first) first.focus();
    } else if (restoreFocus) {
      toggle.focus();
    }
  }

  if (toggle && sidebar) {
    toggle.addEventListener("click", function () {
      setNav(!sidebar.classList.contains("nav-open"), false);
    });
    if (closeBtn) closeBtn.addEventListener("click", function () { setNav(false, true); });
    if (backdrop) backdrop.addEventListener("click", function () { setNav(false, true); });
    doc.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && sidebar.classList.contains("nav-open")) {
        setNav(false, true);
      }
    });
    // Close the drawer when a nav link is chosen (same-page anchors too).
    sidebar.addEventListener("click", function (event) {
      var link = event.target.closest("a");
      if (link && sidebar.classList.contains("nav-open")) setNav(false, false);
    });
    // Reset when returning to desktop width.
    window.addEventListener("resize", function () {
      if (window.innerWidth > 900 && sidebar.classList.contains("nav-open")) {
        setNav(false, false);
      }
    });
  }

  /* ---------- Mobile horizontal scrollers: active item + keyboard focus ---------- */
  var mobileScrollerQuery = window.matchMedia("(max-width: 640px)");

  function isMobileScroller() {
    return mobileScrollerQuery.matches;
  }

  function clampScroll(value, scroller) {
    var max = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
    return Math.max(0, Math.min(value, max));
  }

  function itemSpan(scroller, item) {
    var sRect = scroller.getBoundingClientRect();
    var iRect = item.getBoundingClientRect();
    if (!sRect.width || !iRect.width) return null;
    var left = iRect.left - sRect.left - scroller.clientLeft + scroller.scrollLeft;
    return { left: left, right: left + iRect.width, width: iRect.width };
  }

  // Center an item in the scroller (used for the active step).
  function centerItem(scroller, item) {
    var span = itemSpan(scroller, item);
    if (!span) return;
    var target = span.left - (scroller.clientWidth - span.width) / 2;
    scroller.scrollLeft = clampScroll(target, scroller);
  }

  // Put an item at the leading edge, leaving a gutter for its focus ring.
  function alignItemStart(scroller, item, gutter) {
    var span = itemSpan(scroller, item);
    if (!span) return;
    scroller.scrollLeft = clampScroll(span.left - (gutter || 0), scroller);
  }

  // Minimal horizontal scroll: bring the whole item plus a focus-ring margin into view.
  function revealItem(scroller, item, margin) {
    var span = itemSpan(scroller, item);
    if (!span) return;
    var viewLeft = scroller.scrollLeft;
    var viewRight = viewLeft + scroller.clientWidth;
    var target = viewLeft;
    if (span.left - margin < viewLeft) {
      target = span.left - margin;
    } else if (span.right + margin > viewRight) {
      target = span.right + margin - scroller.clientWidth;
    }
    if (target !== viewLeft) {
      scroller.scrollLeft = clampScroll(target, scroller);
    }
  }

  function revealFocused(event) {
    if (!isMobileScroller()) return;
    var target = event.target && event.target.closest
      ? event.target.closest(".step-link, .job-item")
      : null;
    if (!target) return;
    var scroller = target.closest(".stepper, .job-list");
    if (!scroller) return;
    var margin = scroller.classList.contains("job-list") ? 8 : 4;
    revealItem(scroller, target, margin);
    // Re-apply after the browser's own focus scrolling has settled.
    if (window.requestAnimationFrame) {
      window.requestAnimationFrame(function () {
        var active = doc.activeElement;
        if (!active || !scroller.contains(active)) return;
        var focused = active.closest(".step-link, .job-item");
        if (focused) revealItem(scroller, focused, margin);
      });
    }
  }
  doc.addEventListener("focusin", revealFocused);

  function syncStepperReveal() {
    if (!isMobileScroller()) return;
    var stepper = doc.querySelector(".stepper");
    if (!stepper) return;
    var active = doc.activeElement;
    var activeLink = active && active.closest ? active.closest(".step-link") : null;
    if (activeLink && stepper.contains(activeLink)) {
      revealItem(stepper, activeLink, 4);
      return;
    }
    var current = stepper.querySelector(".step-item.is-current");
    if (current) centerItem(stepper, current);
  }

  function syncJobReveal() {
    if (!isMobileScroller()) return;
    var list = doc.querySelector(".job-list");
    if (!list) return;
    var active = doc.activeElement;
    var activeJob = active && active.closest ? active.closest(".job-item") : null;
    if (activeJob && list.contains(activeJob)) {
      revealItem(list, activeJob, 8);
      return;
    }
    var current = list.querySelector('.job-item[aria-current="true"]');
    if (current) alignItemStart(list, current, 8);
  }

  function revealCurrent() {
    syncStepperReveal();
    syncJobReveal();
  }

  // Run now, then again once stylesheets/layout are ready (WebKit can run defer
  // scripts before CSS applies), on resize/layout changes, and on bfcache restore.
  var revealFrame = 0;
  function queueReveal() {
    if (!window.requestAnimationFrame) {
      revealCurrent();
      return;
    }
    if (revealFrame) window.cancelAnimationFrame(revealFrame);
    revealFrame = window.requestAnimationFrame(function () {
      revealFrame = 0;
      revealCurrent();
    });
  }

  revealCurrent();
  queueReveal();
  if (doc.readyState === "loading") {
    doc.addEventListener("DOMContentLoaded", queueReveal);
  }
  window.addEventListener("load", function () {
    revealCurrent();
    queueReveal();
  });
  window.addEventListener("pageshow", function () {
    revealCurrent();
    queueReveal();
  });
  window.addEventListener("resize", function () {
    revealCurrent();
    queueReveal();
  });
  if (doc.fonts && doc.fonts.ready && doc.fonts.ready.then) {
    doc.fonts.ready.then(queueReveal).catch(function () {});
  }
  Array.prototype.forEach.call(doc.querySelectorAll('link[rel="stylesheet"]'), function (link) {
    link.addEventListener("load", queueReveal);
    link.addEventListener("error", queueReveal);
  });
  if (window.ResizeObserver) {
    var stepperNode = doc.querySelector(".stepper");
    var jobListNode = doc.querySelector(".job-list");
    var scrollerNodes = [stepperNode, jobListNode].filter(Boolean);
    if (scrollerNodes.length) {
      var scrollerObserver = new ResizeObserver(function () {
        revealCurrent();
      });
      scrollerNodes.forEach(function (node) { scrollerObserver.observe(node); });
    }
  }

  /* ---------- Confirm before destructive actions ---------- */
  doc.addEventListener("click", function (event) {
    var el = event.target.closest("[data-confirm]");
    if (!el) return;
    if (el.tagName === "FORM" || el.type === "submit" || el.type === "button") {
      var message = el.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }
  }, true);

  /* ---------- Busy state on submit ---------- */
  doc.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.hasAttribute("data-no-busy")) return;
    if (event.defaultPrevented) return;
    // Defer one tick so constraint validation / confirm handlers can cancel first.
    window.setTimeout(function () {
      if (event.defaultPrevented) return;
      var buttons = form.querySelectorAll('button[type="submit"], button:not([type])');
      buttons.forEach(function (btn) {
        if (btn.disabled) return;
        btn.setAttribute("aria-busy", "true");
        btn.setAttribute("data-busy-original", btn.textContent);
        btn.textContent = btn.getAttribute("data-busy-label") || "处理中…";
        btn.disabled = true;
      });
      var live = doc.getElementById("form-status");
      if (live) live.textContent = "正在提交…";
    }, 0);
  });

  /* ---------- Probe test button label (M1 model settings) ---------- */
  doc.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.hasAttribute("data-probe")) return;
    var submitter = event.submitter;
    if (submitter && submitter.value === "test") {
      submitter.setAttribute("data-busy-label", "正在测试连接…");
    }
  });

  /* ---------- Dirty form indicator ---------- */
  function serialize(form) {
    var data = new FormData(form);
    var parts = [];
    data.forEach(function (value, key) {
      parts.push(key + "=" + String(value));
    });
    return parts.join("&");
  }

  doc.querySelectorAll("form[data-dirty-check]").forEach(function (form) {
    var initial = serialize(form);
    var note = form.querySelector("[data-dirty-note]");
    function update() {
      var dirty = serialize(form) !== initial;
      form.dataset.dirty = dirty ? "true" : "false";
      if (note) note.hidden = !dirty;
    }
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    form.addEventListener("submit", function () {
      form.dataset.dirty = "false";
    });
  });

  /* ---------- Condition rows: show hint when no hard requirement is set ---------- */
  function syncConditions(group) {
    var selects = Array.prototype.slice.call(group.querySelectorAll("select[data-condition-level]"));
    if (!selects.length) return;
    var hasHard = selects.some(function (s) { return s.value === "hard"; });
    var note = group.querySelector("[data-no-hard-note]") ||
      group.parentElement && group.parentElement.querySelector("[data-no-hard-note]");
    if (note) note.hidden = hasHard;
  }
  doc.querySelectorAll("[data-conditions]").forEach(function (group) {
    syncConditions(group);
    group.addEventListener("change", function (event) {
      if (event.target.matches("select[data-condition-level]")) syncConditions(group);
    });
  });

  /* ---------- Print (PDF preview) ---------- */
  doc.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-print]");
    if (!trigger) return;
    event.preventDefault();
    window.print();
  });

  /* ---------- Show chosen file name next to file input ---------- */
  doc.querySelectorAll('input[type="file"][data-file-name-target]').forEach(function (input) {
    var target = doc.getElementById(input.getAttribute("data-file-name-target"));
    if (!target) return;
    input.addEventListener("change", function () {
      target.textContent = input.files && input.files.length
        ? "已选择：" + Array.prototype.map.call(input.files, function (f) { return f.name; }).join("、")
        : "";
    });
  });
})();

const conditions = document.querySelector("[data-no-hard]")?.closest("[data-conditions]");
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
