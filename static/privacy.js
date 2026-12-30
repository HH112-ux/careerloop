/* CareerLoop data & privacy page (M7 frontend).
   Talks only to the /retention/ JSON contract using the server-issued CSRF token.
   No demo data, no simulated responses, no fake success states. */
(function () {
  "use strict";

  var root = document.querySelector("[data-privacy-root]");
  if (!root) return;

  var viewEl = root.querySelector("[data-privacy-view]");
  var loadingEl = root.querySelector("[data-loading]");
  var loadingTitle = root.querySelector("[data-loading-title]");
  var announcer = root.querySelector("[data-announcer]");
  var API_BASE = root.getAttribute("data-api-base") || "/retention/";
  var KINDS = ["resume", "fact", "draft"];
  var KIND_LABELS = { resume: "简历初稿", fact: "经历事实", draft: "按岗草稿", account: "账户" };
  var CATEGORY_LABELS = {
    education: "教育",
    skill: "技能",
    project: "项目",
    internship: "实习",
    contribution: "个人贡献",
    experience: "其他经历"
  };
  var DAY_MS = 24 * 60 * 60 * 1000;

  var CONFIG = {
    username: root.getAttribute("data-username") || "",
    loginUrl: root.getAttribute("data-login-url") || "/login/",
    accountUrl: root.getAttribute("data-account-url") || "/account/",
    resumesUrl: root.getAttribute("data-resumes-url") || "/resumes/",
    factsUrl: root.getAttribute("data-facts-url") || "/facts/",
    rewritingUrl: root.getAttribute("data-rewriting-url") || "/rewrite/",
    newResumeUrl: root.getAttribute("data-new-resume-url") || "/resumes/new/",
    overviewUrl: "/privacy/"
  };

  var state = {
    csrf: "",
    nowMs: Date.now(),
    items: [],
    reminders: [],
    deletions: [],
    details: Object.create(null),
    labels: Object.create(null),
    notice: null,
    noticeFocus: false,
    busy: null,
    currentView: "overview",
    overviewBuilt: false,
    impact: null,
    result: null,
    closed: false,
    accountReceipt: null,
    pendingRestore: null,
    loadSeq: 0,
    viewSeq: 0
  };

  /* ---------- tiny DOM helpers (text nodes only) ---------- */

  function clear(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function append(node, children) {
    if (children === null || children === undefined || children === false) return;
    if (Array.isArray(children)) {
      children.forEach(function (child) { append(node, child); });
      return;
    }
    if (children && children.nodeType) {
      node.appendChild(children);
      return;
    }
    node.appendChild(document.createTextNode(String(children)));
  }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "text") { node.textContent = String(value); return; }
        if (key === "className") { node.className = String(value); return; }
        if (key === "dataset") {
          Object.keys(value).forEach(function (k) {
            if (value[k] !== null && value[k] !== undefined) node.dataset[k] = String(value[k]);
          });
          return;
        }
        if (key === "hidden" || key === "disabled" || key === "checked") {
          if (value) node[key] = true;
          return;
        }
        node.setAttribute(key, value === true ? "" : String(value));
      });
    }
    append(node, children);
    return node;
  }

  function focusEl(node, preventScroll) {
    if (!node || typeof node.focus !== "function") return;
    try {
      node.focus({ preventScroll: !!preventScroll });
    } catch (e) {
      try { node.focus(); } catch (e2) { /* ignore */ }
    }
  }

  function scrollViewTop() {
    try { window.scrollTo(0, 0); } catch (e) { /* ignore */ }
  }

  function announce(text) {
    if (!announcer || !text) return;
    announcer.textContent = "";
    window.setTimeout(function () { announcer.textContent = text; }, 40);
  }

  /* ---------- formatting / validation ---------- */

  function parseTime(value) {
    if (typeof value === "number") return value;
    if (typeof value !== "string" || !value) return NaN;
    var t = Date.parse(value);
    return isNaN(t) ? NaN : t;
  }

  function pad(n) { return n < 10 ? "0" + n : String(n); }

  function shanghaiParts(date) {
    try {
      var fmt = new Intl.DateTimeFormat("en-GB", {
        timeZone: "Asia/Shanghai",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      });
      var parts = {};
      fmt.formatToParts(date).forEach(function (p) { parts[p.type] = p.value; });
      var hour = parts.hour === "24" ? "00" : parts.hour;
      if (parts.year && parts.month && parts.day) {
        return { date: parts.year + "-" + parts.month + "-" + parts.day, time: hour + ":" + parts.minute };
      }
    } catch (e) { /* fall through */ }
    return null;
  }

  function formatDateTime(value) {
    var ms = parseTime(value);
    if (isNaN(ms)) return "—";
    var parts = shanghaiParts(new Date(ms));
    if (parts) return parts.date + " " + parts.time;
    var d = new Date(ms);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function formatDuration(ms) {
    var totalMinutes = Math.floor(Math.max(0, ms) / 60000);
    if (totalMinutes < 1) return "不足 1 分钟";
    var days = Math.floor(totalMinutes / 1440);
    var hours = Math.floor((totalMinutes % 1440) / 60);
    var minutes = totalMinutes % 60;
    if (days > 0) return days + " 天" + (hours ? " " + hours + " 小时" : "");
    if (hours > 0) return hours + " 小时" + (minutes ? " " + minutes + " 分钟" : "");
    return minutes + " 分钟";
  }

  function itemStatusLine(item) {
    var ms = parseTime(item.expires_at);
    if (isNaN(ms)) return "到期时间未知";
    if (item.status !== "active") {
      var over = state.nowMs - ms;
      return over > 0 ? "已到期（已超过到期时间 " + formatDuration(over) + "）" : "已到期";
    }
    var diff = ms - state.nowMs;
    if (diff <= 0) return "剩余不足 1 分钟";
    return "剩余 " + formatDuration(diff);
  }

  function itemPhase(item) {
    if (item.status !== "active") {
      return { key: "expired", label: "已到期", badge: "badge-danger", desc: "已到期，不能续留、读取或处理" };
    }
    var ms = parseTime(item.expires_at);
    var diff = isNaN(ms) ? Infinity : ms - state.nowMs;
    if (diff <= DAY_MS) {
      return { key: "last", label: "最后提醒", badge: "badge-danger", desc: "不足 1 天到期，已进入最后提醒窗口" };
    }
    if (diff <= 7 * DAY_MS) {
      return { key: "expiring", label: "临近到期", badge: "badge-warning", desc: "已进入到期前 7 天提醒窗口" };
    }
    return { key: "active", label: "活跃", badge: "badge-neutral", desc: "尚未进入提醒窗口" };
  }

  function remindersFor(item) {
    return state.reminders.filter(function (r) {
      return r && r.kind === item.kind && String(r.id) === String(item.id) &&
        parseTime(r.expires_at) === parseTime(item.expires_at);
    });
  }

  function reminderLine(item) {
    var list = remindersFor(item);
    var days = list.map(function (r) { return r.days; });
    var labels = [];
    if (days.indexOf(7) !== -1) labels.push("7 天提醒已发送");
    if (days.indexOf(1) !== -1) labels.push("1 天提醒已发送");
    if (item.status !== "active") {
      return labels.length ? labels.join("、") + "（资料已到期，提醒已失效）" : "资料已到期，原提醒已失效";
    }
    var phase = itemPhase(item);
    if (phase.key === "last" && days.indexOf(1) === -1) labels.push("已进入最后提醒窗口，1 天提醒尚未生成");
    if (phase.key === "expiring" && days.indexOf(7) === -1) labels.push("已进入 7 天提醒窗口，提醒尚未生成");
    if (!labels.length) return "尚未进入提醒窗口";
    return labels.join("、");
  }

  function deriveDetailLabel(kind, id, data) {
    data = data || {};
    if (kind === "resume") {
      var title = typeof data.title === "string" && data.title.trim();
      return title ? "简历《" + data.title.trim() + "》" : "简历 #" + id;
    }
    if (kind === "fact") {
      var cat = typeof data.category === "string" && data.category.trim();
      return "经历事实 #" + id + (cat ? " · " + (CATEGORY_LABELS[data.category] || data.category) : "");
    }
    var job = data.job_id !== undefined && data.job_id !== null ? data.job_id : "—";
    var ver = data.body_version !== undefined && data.body_version !== null ? data.body_version : "—";
    return "按岗草稿 #" + id + " · 岗位 #" + job + " · 第 " + ver + " 版";
  }

  function itemLabel(item) {
    var key = item.kind + ":" + item.id;
    var detail = state.details[key];
    if (item.kind === "draft") return deriveDetailLabel("draft", item.id, detail || item);
    if (detail && (detail.title || detail.category)) return deriveDetailLabel(item.kind, item.id, detail);
    if (state.labels[key]) return state.labels[key];
    return (KIND_LABELS[item.kind] || item.kind) + " #" + item.id;
  }

  function findItem(kind, id) {
    for (var i = 0; i < state.items.length; i += 1) {
      if (state.items[i].kind === kind && String(state.items[i].id) === String(id)) return state.items[i];
    }
    return null;
  }

  function isId(value) {
    return (typeof value === "string" || typeof value === "number") && /^\d+$/.test(String(value));
  }

  function isToken(value) {
    return typeof value === "string" && value.trim().length > 0;
  }

  function arr(value) {
    return Array.isArray(value) ? value : [];
  }

  function hasLen(value) {
    return Array.isArray(value) && value.length > 0;
  }

  function safeInternalUrl(value) {
    if (typeof value !== "string" || !value) return null;
    if (value.charAt(0) !== "/" || value.charAt(1) === "/" || value.charAt(1) === "\\") return null;
    if (value.indexOf("\\") !== -1 || /[\r\n]/.test(value)) return null;
    return value;
  }

  function loginUrlWithNext() {
    var sep = CONFIG.loginUrl.indexOf("?") === -1 ? "?" : "&";
    return CONFIG.loginUrl + sep + "next=" + encodeURIComponent(CONFIG.overviewUrl);
  }

  function formatIds(ids, prefix) {
    var list = arr(ids);
    if (!list.length) return "";
    var p = prefix || "#";
    var shown = list.slice(0, 8).map(function (id) { return p + id; }).join("、");
    return list.length > 8 ? shown + " 等 " + list.length + " 项" : shown;
  }

  function formatEntityIds(ids) {
    var list = arr(ids);
    if (!list.length) return "";
    var shown = list.slice(0, 8).map(function (id) { return "经历事实 #" + id; }).join("、");
    return list.length > 8 ? shown + " 等 " + list.length + " 项" : shown;
  }

  function formatBlockIds(blocks) {
    return arr(blocks).map(function (block) {
      var b = String(block);
      return /^b\d+$/.test(b) ? "第 " + b.slice(1) + " 行（" + b + "）" : b;
    }).join("、");
  }

  /* ---------- API ---------- */

  function api(path, options) {
    options = options || {};
    var url = API_BASE + String(path || "").replace(/^\/+/, "");
    var init = {
      method: options.method || "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Accept": "application/json" }
    };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      if (state.csrf) init.headers["X-CSRFToken"] = state.csrf;
      init.body = JSON.stringify(options.body);
    }
    return fetch(url, init).then(function (response) {
      return response.text().then(function (text) {
        var isJson = false;
        var data = null;
        if (text) {
          try { data = JSON.parse(text); isJson = true; } catch (e) { isJson = false; data = null; }
        }
        return { ok: response.ok, status: response.status, isJson: isJson, data: data, networkError: false };
      });
    }).catch(function () {
      return { ok: false, status: 0, isJson: false, data: null, networkError: true };
    });
  }

  function isOkJson(res) {
    return !!(res && res.ok && res.isJson && res.data && typeof res.data === "object");
  }

  function errorCode(res) {
    if (res && res.data && res.data.error && typeof res.data.error.code === "string") return res.data.error.code;
    return "";
  }

  function errorMessage(res) {
    if (res && res.networkError) return "无法连接服务器，请检查网络后重试。";
    if (res && res.data && res.data.error && typeof res.data.error.message === "string" && res.data.error.message.trim()) {
      return res.data.error.message.trim();
    }
    if (res && res.invalid) return "服务器响应格式不符合预期。";
    if (res && res.status) return "服务器返回错误（HTTP " + res.status + "）。";
    return "操作未完成，请稍后重试。";
  }

  function describeError(res) {
    return { code: errorCode(res), message: errorMessage(res), status: res ? res.status : 0 };
  }

  function validOverviewData(data) {
    return !!(data && typeof data === "object" &&
      Array.isArray(data.items) && Array.isArray(data.reminders) && Array.isArray(data.deletions));
  }

  /* ---------- routing ---------- */

  function parseLocation() {
    var params = new URLSearchParams(window.location.search);
    return {
      view: params.get("view") || "overview",
      kind: params.get("kind") || "",
      id: params.get("id") || ""
    };
  }

  function buildUrl(params) {
    if (!params || !params.view || params.view === "overview") return CONFIG.overviewUrl;
    var q = ["view=" + encodeURIComponent(params.view)];
    if (params.kind) q.push("kind=" + encodeURIComponent(params.kind));
    if (params.id !== undefined && params.id !== null && params.id !== "") {
      q.push("id=" + encodeURIComponent(params.id));
    }
    return CONFIG.overviewUrl + "?" + q.join("&");
  }

  function captureFocusTarget(trigger) {
    var active = document.activeElement;
    if ((!active || !active.getAttribute || !active.getAttribute("data-action")) &&
        trigger && trigger.getAttribute && trigger.getAttribute("data-action")) {
      active = trigger;
    }
    if (!active || !active.getAttribute) return null;
    var card = active.closest ? active.closest("[data-key]") : null;
    return {
      key: card ? card.getAttribute("data-key") : null,
      action: active.getAttribute("data-action")
    };
  }

  function pushView(params, trigger) {
    var current = parseLocation();
    if (current.view === "overview" && params.view !== "overview") {
      state.pendingRestore = { scroll: window.scrollY, focus: captureFocusTarget(trigger) };
    }
    history.pushState({ cl: true, from: current.view, fromParams: current }, "", buildUrl(params));
    renderRoute(params);
  }

  function goOverviewFresh() {
    state.pendingRestore = null;
    history.replaceState({ cl: true, from: null }, "", CONFIG.overviewUrl);
    state.currentView = "overview";
    loadOverview();
  }

  function onBack(event) {
    if (event) event.preventDefault();
    if (state.busy) return;
    if (history.state && history.state.cl && history.state.from) {
      history.back();
    } else {
      goOverviewFresh();
    }
  }

  function renderRoute(params) {
    state.busy = null;
    if (params.view !== "overview") {
      state.notice = null;
      state.noticeFocus = false;
    }
    switch (params.view) {
      case "impact":
        state.currentView = "impact";
        loadImpactRoute(params.kind, params.id);
        break;
      case "account-impact":
        state.currentView = "account-impact";
        loadAccountImpactRoute();
        break;
      case "result":
        state.currentView = "result";
        loadResultRoute(params.kind, params.id);
        break;
      case "draft":
        state.currentView = "draft";
        loadDraftRoute(params.id);
        break;
      case "account-closed":
        if (state.closed && state.accountReceipt) {
          state.currentView = "account-closed";
          clear(viewEl);
          loadingEl.hidden = true;
          viewEl.hidden = false;
          renderAccountClosedView(state.accountReceipt);
        } else {
          loadOverview();
        }
        break;
      default:
        state.currentView = "overview";
        loadOverview({ restore: state.pendingRestore });
        break;
    }
  }

  /* ---------- loading state / generic state card ---------- */

  function showViewLoading(text) {
    clear(viewEl);
    state.overviewBuilt = false;
    viewEl.hidden = true;
    loadingEl.hidden = false;
    loadingEl.setAttribute("aria-busy", "true");
    if (loadingTitle && text) loadingTitle.textContent = text;
    root.setAttribute("aria-busy", "true");
  }

  function renderStateView(opts) {
    opts = opts || {};
    clear(viewEl);
    scrollViewTop();
    state.overviewBuilt = false;
    state.currentView = "state";
    loadingEl.hidden = true;
    viewEl.hidden = false;
    root.removeAttribute("aria-busy");
    var wrap = el("div", { className: "privacy-view privacy-state-view", dataset: { view: "state" } });
    var card = el("section", { className: "card panel privacy-state", "aria-labelledby": "privacy-state-title" });
    if (opts.back) {
      var back = el("a", { className: "back-link privacy-back", href: CONFIG.overviewUrl, dataset: { action: "back" } }, "← 返回数据与隐私");
      card.appendChild(back);
    }
    if (opts.kicker) card.appendChild(el("p", { className: "kicker" }, opts.kicker));
    var h = el("h2", { id: "privacy-state-title", className: "privacy-state-title", tabindex: "-1" }, opts.title || "提示");
    card.appendChild(h);
    if (opts.body) card.appendChild(el("p", { className: "stage-note" }, opts.body));
    if (opts.code) card.appendChild(el("p", { className: "small muted mono privacy-error-code" }, "错误代码：" + opts.code));
    if (hasLen(opts.actions)) {
      var actions = el("div", { className: "actions privacy-state-actions" });
      opts.actions.forEach(function (a) {
        if (a.href) {
          actions.appendChild(el("a", {
            className: "btn",
            "data-variant": a.primary ? null : "outline",
            href: a.href
          }, a.label));
        } else {
          var b = el("button", {
            type: "button",
            className: "btn",
            "data-variant": a.primary ? null : "outline"
          }, a.label);
          if (typeof a.onClick === "function") b.addEventListener("click", a.onClick);
          actions.appendChild(b);
        }
      });
      card.appendChild(actions);
    }
    wrap.appendChild(card);
    viewEl.appendChild(wrap);
    focusEl(h);
    return wrap;
  }

  function renderNotFound(viewName, title, body) {
    state.viewSeq += 1;
    state.busy = null;
    renderStateView({
      kicker: "数据与隐私",
      title: title,
      body: body,
      actions: [{ label: "返回数据与隐私", primary: true, onClick: goOverviewFresh }]
    });
    state.currentView = "not-found";
  }

  function showUnavailable(status) {
    state.viewSeq += 1;
    state.busy = null;
    state.overviewBuilt = false;
    var suffix = status ? "（HTTP " + status + "）" : "";
    renderStateView({
      kicker: "数据与隐私",
      title: "留存接口尚未接通",
      body: "当前环境未检测到服务器的留存与删除接口" + suffix + "。为避免误导，此页面不会展示示例数据、模拟结果或执行删除操作。接通 M7 后端接口后，这里会显示您的真实资料、到期提醒、删除影响与回执。",
      code: "interface_unavailable",
      actions: [
        { label: "重新检查", primary: true, onClick: goOverviewFresh },
        { label: "前往账户设置", href: CONFIG.accountUrl }
      ]
    });
    state.currentView = "unavailable";
  }

  function showErrorState(title, message, code, retryFn) {
    state.viewSeq += 1;
    state.busy = null;
    state.overviewBuilt = false;
    renderStateView({
      kicker: "数据与隐私",
      title: title,
      body: message,
      code: code || null,
      actions: [
        { label: "重试", primary: true, onClick: retryFn },
        { label: "前往账户设置", href: CONFIG.accountUrl }
      ]
    });
    state.currentView = "error";
  }

  function showAuthExpired() {
    state.viewSeq += 1;
    state.busy = null;
    state.overviewBuilt = false;
    state.items = [];
    state.reminders = [];
    state.deletions = [];
    state.details = Object.create(null);
    state.labels = Object.create(null);
    state.notice = null;
    state.noticeFocus = false;
    state.impact = null;
    state.result = null;
    state.closed = false;
    state.accountReceipt = null;
    renderStateView({
      kicker: "会话已失效",
      title: "登录已失效",
      body: "当前登录会话已结束，无法继续查看或操作数据与隐私。为避免显示过期信息，页面已清除本次加载的内容。请重新登录后再试。",
      actions: [
        { label: "重新登录", primary: true, href: loginUrlWithNext() },
        { label: "返回首页", href: "/" }
      ]
    });
    state.currentView = "auth";
    announce("登录已失效，请重新登录。");
  }

  /* ---------- overview data loading ---------- */

  function loadDetails(items) {
    var active = arr(items).filter(function (item) { return item && item.status === "active"; });
    var nextDetails = Object.create(null);
    return Promise.all(active.map(function (item) {
      if (KINDS.indexOf(item.kind) === -1 || !isId(item.id)) return Promise.resolve({});
      return api(item.kind + "/" + item.id + "/").then(function (res) {
        if (res.status === 401) return { auth: true };
        if (res.isJson && res.ok && res.data && res.data.kind === item.kind && String(res.data.id) === String(item.id)) {
          if (res.data.status === "active") {
            var d = { title: null, category: null, hasRemaining: false };
            if (typeof res.data.title === "string") d.title = res.data.title;
            if (typeof res.data.category === "string") d.category = res.data.category;
            if (res.data.job_id !== undefined && res.data.job_id !== null) d.job_id = res.data.job_id;
            if (res.data.body_version !== undefined && res.data.body_version !== null) d.body_version = res.data.body_version;
            if (res.data.needs_review !== undefined) d.needs_review = !!res.data.needs_review;
            if (res.data.remaining_text !== undefined && res.data.remaining_text !== null) d.hasRemaining = true;
            nextDetails[item.kind + ":" + item.id] = d;
          }
        }
        return {};
      });
    })).then(function (results) {
      var authFailed = results.some(function (r) { return r && r.auth; });
      if (authFailed) return { auth: true };
      state.details = nextDetails;
      active.forEach(function (item) {
        var key = item.kind + ":" + item.id;
        var d = state.details[key];
        if (item.kind === "resume" && d && d.title) state.labels[key] = deriveDetailLabel("resume", item.id, d);
        if (item.kind === "fact" && d && d.category) state.labels[key] = deriveDetailLabel("fact", item.id, d);
      });
      return { auth: false };
    });
  }

  function applyOverviewData(data) {
    if (typeof data.csrf_token === "string" && data.csrf_token) state.csrf = data.csrf_token;
    var now = parseTime(data.now);
    state.nowMs = isNaN(now) ? Date.now() : now;
    state.items = data.items;
    state.reminders = data.reminders;
    state.deletions = data.deletions;
  }

  function loadOverview(opts) {
    opts = opts || {};
    state.currentView = "overview";
    if (!opts.silent) {
      state.busy = null;
      showViewLoading("正在读取留存状态…");
    }
    var seq = ++state.loadSeq;
    var viewSeq = ++state.viewSeq;
    root.setAttribute("aria-busy", "true");
    return api("").then(function (res) {
      if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
      if (!res.ok || !res.isJson || !validOverviewData(res.data)) {
        root.removeAttribute("aria-busy");
        return handleOverviewFailure(res, opts);
      }
      applyOverviewData(res.data);
      return loadDetails(state.items).then(function (detailResult) {
        if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
        root.removeAttribute("aria-busy");
        if (detailResult && detailResult.auth) return showAuthExpired();
        if (state.currentView !== "overview") return;
        state.overviewBuilt = true;
        loadingEl.hidden = true;
        viewEl.hidden = false;
        renderOverview();
        if (opts.restore) {
          var restore = opts.restore;
          state.pendingRestore = null;
          restoreOverviewState(restore);
        } else {
          var pageHeading = document.getElementById("privacy-page-title");
          if (pageHeading) focusEl(pageHeading);
        }
      });
    });
  }

  function handleOverviewFailure(res, opts) {
    var code = errorCode(res);
    if (res.status === 401 || code === "login_required") return showAuthExpired();
    if (!res.isJson) {
      if (res.networkError) {
        if (opts && opts.silent && state.overviewBuilt) {
          showOverviewNotice({
            tone: "danger",
            title: "刷新失败",
            body: "无法连接服务器，当前显示的是上一次成功读取的状态。",
            action: { label: "重试", onClick: function () { onRefreshOverview(); } },
            announce: true
          }, true, false);
          restoreRefreshControl();
          return;
        }
        return showErrorState("暂时无法读取留存状态", "无法连接服务器，请检查网络后重试。没有显示任何模拟数据。", "network_error", function () { loadOverview(); });
      }
      return showUnavailable(res.status);
    }
    var message = errorMessage(res);
    if (opts && opts.silent && state.overviewBuilt) {
      showOverviewNotice({
        tone: "danger",
        title: "刷新失败",
        body: message + " 当前显示的是上一次成功读取的状态。",
        action: { label: "重试", onClick: function () { onRefreshOverview(); } },
        announce: true
      }, true, false);
      restoreRefreshControl();
      return;
    }
    var retryable = res.status === 503 || code === "retry" || res.invalid;
    showErrorState(
      retryable ? "暂时无法读取留存状态" : "无法读取留存状态",
      message + " 没有显示任何模拟数据。",
      code || null,
      function () { loadOverview(); }
    );
  }

  function restoreRefreshControl() {
    var btn = root.querySelector('[data-action="refresh"]');
    if (btn) {
      btn.removeAttribute("aria-busy");
      btn.removeAttribute("aria-disabled");
      btn.textContent = "刷新状态";
    }
  }

  function onRefreshOverview() {
    if (state.busy) return;
    state.busy = "refresh";
    state.noticeFocus = false;
    var btn = root.querySelector('[data-action="refresh"]');
    if (btn) {
      btn.setAttribute("aria-busy", "true");
      btn.setAttribute("aria-disabled", "true");
      btn.textContent = "正在刷新…";
    }
    var seq = ++state.loadSeq;
    var viewSeq = ++state.viewSeq;
    root.setAttribute("aria-busy", "true");
    api("").then(function (res) {
      if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
      state.busy = null;
      if (!res.ok || !res.isJson || !validOverviewData(res.data)) {
        root.removeAttribute("aria-busy");
        if (res.status === 401 || errorCode(res) === "login_required") return showAuthExpired();
        var message = res.networkError
          ? "无法连接服务器，请检查网络后重试。"
          : (res.isJson ? errorMessage(res) : "服务器返回了无法识别的内容（HTTP " + res.status + "）。");
        showOverviewNotice({
          tone: "danger",
          title: "刷新失败",
          body: message + " 当前显示的是上一次成功读取的状态。",
          action: { label: "重试", onClick: function () { onRefreshOverview(); } },
          announce: true
        }, true, false);
        restoreRefreshControl();
        return;
      }
      applyOverviewData(res.data);
      loadDetails(state.items).then(function (detailResult) {
        if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
        root.removeAttribute("aria-busy");
        if (detailResult && detailResult.auth) return showAuthExpired();
        if (state.currentView !== "overview") return;
        state.notice = null;
        state.noticeFocus = false;
        renderOverview();
        var rb = root.querySelector('[data-action="refresh"]');
        if (rb) focusEl(rb, true);
        announce("已刷新留存状态。");
      });
    });
  }

  function refreshCsrfOnly(done) {
    var seq = ++state.loadSeq;
    var viewSeq = ++state.viewSeq;
    api("").then(function (res) {
      if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
      if (res.status === 401) { showAuthExpired(); return; }
      if (res.isJson && res.ok && res.data && typeof res.data.csrf_token === "string" && res.data.csrf_token) {
        state.csrf = res.data.csrf_token;
        if (done) done(true);
        return;
      }
      if (done) done(false);
    });
  }

  function silentSyncOverview(focusSelector) {
    var seq = ++state.loadSeq;
    var viewSeq = ++state.viewSeq;
    api("").then(function (res) {
      if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
      if (state.busy) return;
      if (!res.ok || !res.isJson || !validOverviewData(res.data)) return;
      if (state.currentView !== "overview") return;
      var notice = state.notice;
      var noticeFocus = state.noticeFocus;
      var activeBefore = document.activeElement;
      var activeWasNotice = !!(activeBefore && activeBefore.getAttribute && activeBefore.getAttribute("data-notice-tone"));
      var activeAction = activeBefore && activeBefore.getAttribute ? activeBefore.getAttribute("data-action") : null;
      var activeCard = activeBefore && activeBefore.closest ? activeBefore.closest("[data-key]") : null;
      var activeKey = activeCard ? activeCard.getAttribute("data-key") : null;
      applyOverviewData(res.data);
      loadDetails(state.items).then(function (detailResult) {
        if (seq !== state.loadSeq || viewSeq !== state.viewSeq) return;
        if (state.busy) return;
        if (detailResult && detailResult.auth) return showAuthExpired();
        if (state.currentView !== "overview") return;
        state.notice = notice;
        state.noticeFocus = noticeFocus;
        renderOverviewSections();
        if (activeWasNotice || noticeFocus) {
          var n = root.querySelector("[data-notice-tone]");
          if (n) focusEl(n, true);
        } else if (focusSelector) {
          var target = root.querySelector(focusSelector);
          if (target) focusEl(target, true);
        } else if (activeKey && activeAction) {
          var sameCard = root.querySelector('[data-key="' + activeKey + '"] [data-action="' + activeAction + '"]');
          if (sameCard) focusEl(sameCard, true);
        } else if (activeAction) {
          var sameAction = root.querySelector('[data-action="' + activeAction + '"]');
          if (sameAction) focusEl(sameAction, true);
        }
      });
    });
  }

  /* ---------- overview rendering ---------- */

  function buildOverviewSkeleton() {
    clear(viewEl);
    var wrap = el("div", { className: "privacy-overview", dataset: { overview: "1" } });
    wrap.appendChild(el("div", { dataset: { region: "summary" } }));
    wrap.appendChild(el("div", { dataset: { region: "notice" } }));
    var grid = el("div", { className: "page-grid privacy-grid" });
    var main = el("div", { className: "privacy-main" });
    main.appendChild(el("div", { dataset: { region: "reminders" } }));
    main.appendChild(el("div", { dataset: { region: "materials" } }));
    main.appendChild(el("div", { dataset: { region: "deletions" } }));
    var side = el("aside", { className: "privacy-side", "aria-label": "规则与账户" });
    side.appendChild(buildRulesCard());
    side.appendChild(el("div", { dataset: { region: "account-zone" } }));
    grid.appendChild(main);
    grid.appendChild(side);
    wrap.appendChild(grid);
    viewEl.appendChild(wrap);
    state.overviewBuilt = true;
  }

  function renderOverview() {
    state.currentView = "overview";
    loadingEl.hidden = true;
    viewEl.hidden = false;
    if (!state.overviewBuilt || !viewEl.querySelector("[data-overview]")) buildOverviewSkeleton();
    renderOverviewSections();
  }

  function renderOverviewSections() {
    renderSummary();
    renderNotice();
    renderReminders();
    renderMaterials();
    renderDeletions();
    renderAccountZone();
  }

  function renderSummary() {
    var region = viewEl.querySelector('[data-region="summary"]');
    if (!region) return;
    clear(region);
    var upcoming = state.items.filter(function (it) {
      var phase = itemPhase(it);
      return phase.key === "expiring" || phase.key === "last";
    }).length;
    var expired = state.items.filter(function (it) { return it && it.status !== "active"; }).length;
    var bar = el("div", { className: "summary-bar privacy-summary" });
    var stats = el("div", { className: "privacy-stats", "aria-label": "留存概况" });
    function stat(label, value) {
      return el("span", { className: "privacy-stat" }, [el("strong", {}, String(value)), el("span", {}, " " + label)]);
    }
    stats.appendChild(stat("项资料", state.items.length));
    stats.appendChild(stat("项临近到期", upcoming));
    stats.appendChild(stat("条站内提醒", state.reminders.length));
    stats.appendChild(stat("项已到期", expired));
    stats.appendChild(stat("条删除记录", state.deletions.length));
    bar.appendChild(stats);
    var meta = el("div", { className: "privacy-summary-meta" });
    meta.appendChild(el("span", { className: "small muted" }, "服务器时间 " + formatDateTime(state.nowMs) + "（北京时间）"));
    var refreshBusy = state.busy === "refresh";
    var refreshBtn = el("button", {
      type: "button",
      className: "btn",
      "data-variant": "outline",
      "data-size": "sm",
      dataset: { action: "refresh" },
      "aria-busy": refreshBusy ? "true" : null,
      "aria-disabled": refreshBusy ? "true" : null
    }, refreshBusy ? "正在刷新…" : "刷新状态");
    meta.appendChild(refreshBtn);
    bar.appendChild(meta);
    region.appendChild(bar);
  }

  function renderNotice() {
    var region = viewEl.querySelector('[data-region="notice"]');
    if (!region) return;
    clear(region);
    var notice = state.notice;
    if (!notice) return;
    var tone = notice.tone || "info";
    var cls = tone === "success" ? "alert-success" : tone === "danger" ? "alert-danger" : tone === "warning" ? "alert-warning" : "alert-info";
    var icon = tone === "success" ? "✓" : tone === "danger" || tone === "warning" ? "!" : "i";
    var alert = el("div", {
      className: "alert " + cls + " privacy-notice",
      role: tone === "danger" || tone === "warning" ? "alert" : "status",
      tabindex: "-1",
      dataset: { noticeTone: tone }
    });
    alert.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, icon));
    var body = el("div", { className: "privacy-notice-body" });
    body.appendChild(el("strong", {}, notice.title || "提示"));
    if (notice.body) body.appendChild(el("p", { className: "mb-0" }, notice.body));
    var actions = el("div", { className: "actions privacy-notice-actions" });
    if (notice.action && typeof notice.action.onClick === "function") {
      var actionBtn = el("button", { type: "button", className: "btn", "data-variant": "outline", "data-size": "sm" }, notice.action.label || "重试");
      actionBtn.addEventListener("click", notice.action.onClick);
      actions.appendChild(actionBtn);
    }
    var closeBtn = el("button", { type: "button", className: "btn", "data-variant": "ghost", "data-size": "sm" }, "关闭提示");
    closeBtn.addEventListener("click", function () {
      state.notice = null;
      state.noticeFocus = false;
      renderNotice();
      var rb = root.querySelector('[data-action="refresh"]');
      if (rb) focusEl(rb, true);
    });
    actions.appendChild(closeBtn);
    body.appendChild(actions);
    alert.appendChild(body);
    region.appendChild(alert);
    if (state.noticeFocus) {
      state.noticeFocus = false;
      focusEl(alert, true);
    }
  }

  function showOverviewNotice(notice, focus, renderAll) {
    state.notice = notice;
    state.noticeFocus = !!focus;
    if (renderAll !== false && state.currentView === "overview" && state.overviewBuilt) {
      renderOverviewSections();
    } else {
      renderNotice();
    }
    if (notice && notice.announce) announce(notice.title + (notice.body ? "：" + notice.body : ""));
  }

  function renewButton(item) {
    var busy = state.busy === "renew:" + item.kind + ":" + item.id;
    return el("button", {
      type: "button",
      className: "btn",
      dataset: { action: "renew", kind: item.kind, id: String(item.id) },
      "aria-busy": busy ? "true" : null,
      "aria-disabled": busy ? "true" : null
    }, busy ? "正在续留…" : "续留 90 天");
  }

  function deleteButton(item) {
    return el("button", {
      type: "button",
      className: "btn btn-danger-outline",
      "data-variant": "outline",
      dataset: { action: "delete", kind: item.kind, id: String(item.id) }
    }, item.status === "active" ? "查看影响并删除…" : "清理此资料…");
  }

  function buildReminderCard(reminder) {
    var item = findItem(reminder.kind, reminder.id);
    var current = !!(item && item.status === "active" &&
      parseTime(item.expires_at) === parseTime(reminder.expires_at));
    var kindLabel = KIND_LABELS[reminder.kind] || reminder.kind || "资料";
    var label = item ? itemLabel(item) : ((KIND_LABELS[reminder.kind] || reminder.kind || "资料") + " #" + reminder.id);
    var isLast = reminder.days <= 1;
    var daysLabel = reminder.days === 1 ? "最后提醒 · 提前 1 天" : "到期提醒 · 提前 " + reminder.days + " 天";
    var card = el("article", {
      className: "privacy-reminder timer-card",
      dataset: {
        tone: isLast ? "danger" : "warning",
        key: "reminder:" + reminder.kind + ":" + reminder.id + ":" + reminder.days + ":" + reminder.expires_at
      }
    });
    var head = el("div", { className: "between privacy-reminder-head" });
    var main = el("div", { className: "privacy-reminder-main" });
    var badges = el("div", { className: "cluster privacy-badges" });
    badges.appendChild(el("span", { className: "badge " + (isLast ? "badge-danger" : "badge-warning") }, daysLabel));
    badges.appendChild(el("span", { className: "badge badge-gray" }, kindLabel));
    main.appendChild(badges);
    main.appendChild(el("h3", {}, label));
    var bodyText;
    if (current) {
      bodyText = "将于 " + formatDateTime(reminder.expires_at) + " 到期（北京时间），" + itemStatusLine(item) + "。";
    } else {
      bodyText = "原到期时间 " + formatDateTime(reminder.expires_at) + "。此提醒已失效：对应资料已到期、已续留或已删除，请刷新状态。";
    }
    main.appendChild(el("p", { className: "small muted privacy-reminder-body" }, bodyText));
    head.appendChild(main);
    card.appendChild(head);
    var actions = el("div", { className: "actions privacy-actions" });
    if (current) {
      actions.appendChild(renewButton(item));
      actions.appendChild(deleteButton(item));
    } else {
      actions.appendChild(el("button", { type: "button", className: "btn", "data-variant": "outline", "data-size": "sm", dataset: { action: "refresh" } }, "刷新状态"));
    }
    card.appendChild(actions);
    return card;
  }

  function renderReminders() {
    var region = viewEl.querySelector('[data-region="reminders"]');
    if (!region) return;
    clear(region);
    var section = el("section", { className: "card panel", "aria-labelledby": "privacy-reminders-title" });
    var head = el("div", { className: "card-head" });
    var titleWrap = el("div", {}, [
      el("h2", { id: "privacy-reminders-title" }, "到期提醒"),
      el("p", { className: "card-note" }, "服务器在到期前 7 天与 1 天各生成一次站内提醒。主动续留会从操作时刻重新计算 90 天，并清除该资料的旧提醒。")
    ]);
    head.appendChild(titleWrap);
    head.appendChild(el("span", { className: "count-chip" }, state.reminders.length + " 条"));
    section.appendChild(head);
    if (!state.reminders.length) {
      var empty = el("div", { className: "empty-state" });
      empty.appendChild(el("p", { className: "empty-line" }, "当前没有待处理的到期提醒。"));
      empty.appendChild(el("p", { className: "small muted mb-0" }, "资料进入到期前 7 天或 1 天窗口时，会出现在这里；下方列表也会标出每项资料的状态与剩余时间。"));
      section.appendChild(empty);
      region.appendChild(section);
      return;
    }
    var sorted = state.reminders.slice().sort(function (a, b) {
      var ta = parseTime(a && a.expires_at);
      var tb = parseTime(b && b.expires_at);
      if (isNaN(ta) && isNaN(tb)) return 0;
      if (isNaN(ta)) return 1;
      if (isNaN(tb)) return -1;
      return ta - tb || ((a && a.days) || 0) - ((b && b.days) || 0);
    });
    var list = el("div", { className: "reminder-list privacy-reminders" });
    sorted.forEach(function (reminder) {
      if (reminder && typeof reminder === "object") list.appendChild(buildReminderCard(reminder));
    });
    section.appendChild(list);
    region.appendChild(section);
  }

  function metaPair(label, value) {
    return el("div", {}, [el("dt", {}, label), el("dd", {}, value)]);
  }

  function draftDetailButton(item, label) {
    return el("button", {
      type: "button",
      className: "btn",
      "data-variant": "ghost",
      "data-size": "sm",
      dataset: { action: "draft-view", id: String(item.id) }
    }, label);
  }

  function buildItemCard(item) {
    var phase = itemPhase(item);
    var key = "item:" + item.kind + ":" + item.id;
    var detail = state.details[item.kind + ":" + item.id] || {};
    var wrapper = el("article", {
      className: "card timer-card privacy-item",
      dataset: { key: key, kind: item.kind, id: String(item.id), phase: phase.key, tone: phase.key === "expired" || phase.key === "last" ? "danger" : phase.key === "expiring" ? "warning" : "" }
    });
    var head = el("div", { className: "privacy-item-head" });
    var titleWrap = el("div", { className: "privacy-item-title" });
    var badges = el("div", { className: "cluster privacy-badges" });
    badges.appendChild(el("span", { className: "badge badge-gray" }, KIND_LABELS[item.kind] || item.kind));
    badges.appendChild(el("span", { className: "badge " + phase.badge }, phase.label));
    if (item.kind === "draft" && item.needs_review) badges.appendChild(el("span", { className: "badge badge-success" }, "待复核"));
    if (item.kind === "draft" && detail.hasRemaining) badges.appendChild(el("span", { className: "badge badge-warning" }, "脱钩正文保留"));
    titleWrap.appendChild(badges);
    titleWrap.appendChild(el("h4", { className: "privacy-item-name", tabindex: "-1" }, itemLabel(item)));
    head.appendChild(titleWrap);
    wrapper.appendChild(head);

    var meta = el("dl", { className: "privacy-meta" });
    meta.appendChild(metaPair("最近有效活动", formatDateTime(item.last_used_at)));
    meta.appendChild(metaPair("到期时间", formatDateTime(item.expires_at)));
    meta.appendChild(metaPair("剩余时间", itemStatusLine(item)));
    meta.appendChild(metaPair("当前状态", phase.desc));
    wrapper.appendChild(meta);

    wrapper.appendChild(el("p", { className: "small muted privacy-reminder-line" }, "站内提醒：" + reminderLine(item) + "。"));
    if (item.kind === "draft" && detail.hasRemaining) {
      wrapper.appendChild(el("p", { className: "small privacy-inline-note" }, "此按岗草稿已与旧匹配、工作台和终审脱钩，旧审批已失效，可查看保留正文并返回按岗版本重新开始。"));
    }

    var actions = el("div", { className: "actions privacy-actions" });
    if (item.status === "active") {
      actions.appendChild(renewButton(item));
      actions.appendChild(deleteButton(item));
      var safeUrl = safeInternalUrl(item.url);
      if (item.kind === "draft") {
        if (safeUrl && safeUrl.indexOf("/retention/") === 0) {
          actions.appendChild(draftDetailButton(item, detail.hasRemaining ? "查看剩余正文" : "查看脱钩草稿"));
        } else if (safeUrl) {
          actions.appendChild(el("a", { className: "btn", "data-variant": "ghost", "data-size": "sm", href: safeUrl }, "打开按岗版本"));
        }
        if (detail.hasRemaining) {
          actions.appendChild(el("a", { className: "btn", "data-variant": "ghost", "data-size": "sm", href: CONFIG.rewritingUrl }, "返回按岗版本"));
        }
      } else if (safeUrl) {
        var linkLabel = item.kind === "resume" ? "打开简历" : item.kind === "fact" ? "查看经历" : "打开资料";
        actions.appendChild(el("a", { className: "btn", "data-variant": "ghost", "data-size": "sm", href: safeUrl }, linkLabel));
      }
    } else {
      wrapper.appendChild(el("p", { className: "small privacy-expired-note" }, "已到期：不能再续留、读取或处理，旧链接不会显示原正文。等待后台清理，或先查看影响后清理。"));
      actions.appendChild(deleteButton(item));
    }
    wrapper.appendChild(actions);
    return wrapper;
  }

  function renderMaterials() {
    var region = viewEl.querySelector('[data-region="materials"]');
    if (!region) return;
    clear(region);
    var section = el("section", { className: "card panel privacy-materials", "aria-labelledby": "privacy-materials-title" });
    var head = el("div", { className: "card-head" });
    head.appendChild(el("div", {}, [
      el("h2", { id: "privacy-materials-title" }, "我的资料与留存状态"),
      el("p", { className: "card-note" }, "资料按服务器时间计算 90 天留存；到期后不能续留、读取或处理。优先处理已进入 7 天或最后提醒窗口的资料。")
    ]));
    head.appendChild(el("span", { className: "count-chip" }, state.items.length + " 项"));
    section.appendChild(head);

    if (!state.items.length) {
      var empty = el("div", { className: "empty-state" });
      empty.appendChild(el("p", { className: "empty-line" }, "还没有需要保留的简历、经历事实或按岗草稿。"));
      var links = el("div", { className: "actions" });
      links.appendChild(el("a", { className: "btn", "data-variant": "outline", "data-size": "sm", href: CONFIG.newResumeUrl }, "新建简历初稿"));
      links.appendChild(el("a", { className: "btn", "data-variant": "ghost", "data-size": "sm", href: CONFIG.factsUrl }, "打开经历档案"));
      empty.appendChild(links);
      section.appendChild(empty);
      region.appendChild(section);
      return;
    }

    ["resume", "fact", "draft"].forEach(function (kind) {
      var items = state.items.filter(function (it) { return it && it.kind === kind; }).slice().sort(function (a, b) {
        var ta = parseTime(a.expires_at);
        var tb = parseTime(b.expires_at);
        if (isNaN(ta) && isNaN(tb)) return 0;
        if (isNaN(ta)) return 1;
        if (isNaN(tb)) return -1;
        return ta - tb || Number(a.id) - Number(b.id);
      });
      if (!items.length) return;
      var group = el("div", { className: "privacy-group", dataset: { kind: kind } });
      var groupTitle = el("h3", { className: "privacy-group-title" });
      groupTitle.appendChild(el("span", {}, KIND_LABELS[kind] || kind));
      groupTitle.appendChild(el("span", { className: "count-chip" }, items.length + " 项"));
      group.appendChild(groupTitle);
      var list = el("div", { className: "privacy-items" });
      items.forEach(function (item) { list.appendChild(buildItemCard(item)); });
      group.appendChild(list);
      section.appendChild(group);
    });

    var other = state.items.filter(function (it) { return it && KINDS.indexOf(it.kind) === -1; });
    if (other.length) {
      var og = el("div", { className: "privacy-group" });
      og.appendChild(el("h3", { className: "privacy-group-title" }, "其他资料"));
      var ol = el("div", { className: "privacy-items" });
      other.forEach(function (item) { ol.appendChild(buildItemCard(item)); });
      og.appendChild(ol);
      section.appendChild(og);
    }
    region.appendChild(section);
  }

  function receiptStatus(receipt) {
    var pending = receipt.status === "files_pending";
    var backupPending = receipt.backup !== "purged";
    return { pending: pending, backupPending: backupPending, done: !pending && !backupPending };
  }

  function receiptStatusText(receipt) {
    if (receipt.status === "files_pending") return "处理中：文件清除重试中";
    if (receipt.backup !== "purged") return "在线内容已清除，隔离备份待清除";
    return "已完成：在线内容、文件与隔离备份均已清除";
  }

  function kvPair(label, value) {
    return el("div", {}, [el("dt", {}, label), el("dd", {}, value)]);
  }

  function buildReceiptRow(receipt) {
    var kind = receipt.kind || "resume";
    var id = receipt.id;
    var key = "receipt:" + kind + ":" + id;
    var label = kind === "account"
      ? "账户注销"
      : (state.labels[kind + ":" + id] || ((KIND_LABELS[kind] || kind) + " #" + id));
    var st = receiptStatus(receipt);
    var card = el("article", { className: "card privacy-receipt", dataset: { key: key } });
    var head = el("div", { className: "between privacy-receipt-head" });
    var badges = el("div", { className: "cluster privacy-badges" });
    badges.appendChild(el("span", { className: "badge badge-gray" }, kind === "account" ? "账户注销" : (KIND_LABELS[kind] || kind)));
    if (st.pending) badges.appendChild(el("span", { className: "badge badge-warning" }, "处理中：文件清除重试中"));
    else badges.appendChild(el("span", { className: "badge badge-neutral" }, "在线内容已清除"));
    if (kind !== "account") {
      if (st.backupPending) badges.appendChild(el("span", { className: "badge badge-gray" }, "隔离备份待清除"));
      else badges.appendChild(el("span", { className: "badge badge-success" }, st.done ? "已完成：备份已清除" : "备份已清除"));
    }
    head.appendChild(el("strong", {}, label));
    head.appendChild(badges);
    card.appendChild(head);

    var kv = el("dl", { className: "privacy-kv privacy-receipt-meta" });
    kv.appendChild(kvPair("删除时间", formatDateTime(receipt.deleted_at)));
    kv.appendChild(kvPair("最晚清除时间", formatDateTime(receipt.purge_by)));
    if (kind !== "account") {
      kv.appendChild(kvPair("回执状态", st.pending ? "文件清除重试中（files_pending）" : "在线已删除（deleted）"));
      kv.appendChild(kvPair("备份状态", st.backupPending ? "隔离备份待清除（isolated）" : "备份已清除（purged）"));
    }
    card.appendChild(kv);

    var actions = el("div", { className: "actions privacy-actions" });
    if (kind !== "account") {
      var busy = state.busy === "receipt:" + kind + ":" + id;
      actions.appendChild(el("button", {
        type: "button",
        className: "btn",
        "data-variant": "outline",
        "data-size": "sm",
        dataset: { action: "receipt-status", kind: kind, id: String(id) },
        "aria-busy": busy ? "true" : null,
        "aria-disabled": busy ? "true" : null
      }, busy ? "正在查询…" : "刷新处理状态"));
    } else {
      actions.appendChild(el("span", { className: "small muted" }, "账户已注销，会话已失效"));
    }
    card.appendChild(actions);
    return card;
  }

  function renderDeletions() {
    var region = viewEl.querySelector('[data-region="deletions"]');
    if (!region) return;
    clear(region);
    var section = el("section", { className: "card panel", "aria-labelledby": "privacy-deletions-title" });
    var head = el("div", { className: "card-head" });
    head.appendChild(el("div", {}, [
      el("h2", { id: "privacy-deletions-title" }, "删除与清理记录"),
      el("p", { className: "card-note" }, "每次删除都会保留回执。在线内容清除后旧链接立即失效；文件或隔离备份未完成时会继续重试，并如实显示为处理中。")
    ]));
    head.appendChild(el("span", { className: "count-chip" }, state.deletions.length + " 条"));
    section.appendChild(head);
    if (!state.deletions.length) {
      section.appendChild(el("p", { className: "empty-line" }, "还没有删除记录。删除资料或注销账户后，回执会显示在这里。"));
      region.appendChild(section);
      return;
    }
    var list = el("div", { className: "privacy-receipts" });
    state.deletions.slice().sort(function (a, b) {
      var ta = parseTime(a && a.deleted_at);
      var tb = parseTime(b && b.deleted_at);
      if (isNaN(ta) && isNaN(tb)) return 0;
      if (isNaN(ta)) return 1;
      if (isNaN(tb)) return -1;
      return tb - ta;
    }).forEach(function (receipt) {
      if (receipt && typeof receipt === "object") list.appendChild(buildReceiptRow(receipt));
    });
    section.appendChild(list);
    region.appendChild(section);
  }

  function buildRulesCard() {
    var section = el("section", { className: "card panel", "aria-labelledby": "privacy-rules-title" });
    section.appendChild(el("h2", { id: "privacy-rules-title" }, "留存与提醒规则"));
    var rules = [
      "活跃资料在最后一次有效操作后保留 90 天；原始 PDF 与经历事实在删除后仍使用各自的到期时钟。",
      "到期前 7 天与 1 天各生成一次站内提醒；主动续留会从操作时刻重新计算 90 天并清除旧提醒。",
      "到期后不能续留、读取或处理，旧链接不会返回原正文；后台清理失败时会继续重试。",
      "删除前先展示受影响对象与保留项；确认后立即撤销在线绑定并写入回执，旧表单与旧审批失效。",
      "隔离备份最晚在删除后 30 天内清除，以回执中的「最晚清除时间」为准。",
      "注销账户会立即退出所有会话、删除账户及全部在线个人资料，不提供匿名查询。"
    ];
    var ul = el("ul", { className: "checklist privacy-rules" });
    rules.forEach(function (text, index) {
      var li = el("li", {});
      li.appendChild(el("span", { className: "privacy-rule-mark", "aria-hidden": "true" }, String(index + 1)));
      li.appendChild(el("span", {}, text));
      ul.appendChild(li);
    });
    section.appendChild(ul);
    return section;
  }

  function renderAccountZone() {
    var region = viewEl.querySelector('[data-region="account-zone"]');
    if (!region) return;
    clear(region);
    var section = el("section", { className: "card-quiet danger-zone privacy-account-zone", "aria-labelledby": "privacy-account-title" });
    section.appendChild(el("h2", { id: "privacy-account-title" }, "注销整个账户"));
    section.appendChild(el("p", { className: "small" }, "永久删除账户及全部在线个人资料，立即退出所有登录会话。注销前会展示完整影响清单并要求再次确认。"));
    var actions = el("div", { className: "actions privacy-actions" });
    actions.appendChild(el("button", {
      type: "button",
      className: "btn btn-danger-outline",
      "data-variant": "outline",
      "data-size": "sm",
      dataset: { action: "account-impact" }
    }, "查看注销影响…"));
    section.appendChild(actions);
    region.appendChild(section);
  }

  /* ---------- renew / refresh / receipt refresh ---------- */

  function setRenewBusy(kind, id, busy) {
    var buttons = root.querySelectorAll('[data-action="renew"]');
    Array.prototype.forEach.call(buttons, function (btn) {
      if (btn.getAttribute("data-kind") === kind && btn.getAttribute("data-id") === String(id)) {
        if (busy) {
          btn.setAttribute("aria-busy", "true");
          btn.setAttribute("aria-disabled", "true");
          btn.textContent = "正在续留…";
        } else {
          btn.removeAttribute("aria-busy");
          btn.removeAttribute("aria-disabled");
          btn.textContent = "续留 90 天";
        }
      }
    });
  }

  function restoreRenewFocus(kind, id) {
    var btn = root.querySelector('[data-key="item:' + kind + ':' + id + '"] [data-action="renew"]');
    if (btn) { focusEl(btn, true); return; }
    var heading = root.querySelector('[data-key="item:' + kind + ':' + id + '"] h4');
    if (heading) { focusEl(heading, true); return; }
    focusEl(viewEl, true);
  }

  function onRenew(item) {
    if (state.busy || !item || item.status !== "active") return;
    var kind = item.kind;
    var id = String(item.id);
    var oldLabel = itemLabel(item);
    state.loadSeq += 1;
    state.viewSeq += 1;
    state.busy = "renew:" + kind + ":" + id;
    state.noticeFocus = false;
    setRenewBusy(kind, id, true);
    api(kind + "/" + id + "/renew/", { method: "POST", body: {} }).then(function (res) {
      state.busy = null;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && res.data.kind === kind && String(res.data.id) === id && res.data.status === "active") {
        var updated = res.data;
        state.items = state.items.map(function (it) {
          return (it && it.kind === kind && String(it.id) === id) ? updated : it;
        });
        state.reminders = state.reminders.filter(function (r) {
          return !(r && r.kind === kind && String(r.id) === id);
        });
        if (state.currentView !== "overview") return;
        state.notice = {
          tone: "success",
          title: "已续留",
          body: oldLabel + " 已续留 90 天，新的到期时间为 " + formatDateTime(updated.expires_at) + "（北京时间），" + itemStatusLine(updated) + "。该资料的旧站内提醒已清除。",
          announce: true
        };
        state.noticeFocus = false;
        renderOverviewSections();
        restoreRenewFocus(kind, id);
        announce("已续留 " + oldLabel + "，新的到期时间为 " + formatDateTime(updated.expires_at) + "。旧提醒已清除。");
        silentSyncOverview('[data-key="item:' + kind + ':' + id + '"] [data-action="renew"]');
        return;
      }
      handleRenewError(res, item);
    });
  }

  function handleRenewError(res, item) {
    var kind = item.kind;
    var id = String(item.id);
    var code = errorCode(res);
    var status = res.status;

    if (status === 404 || code === "not_found") {
      state.items = state.items.filter(function (it) { return !(it && it.kind === kind && String(it.id) === id); });
      state.reminders = state.reminders.filter(function (r) { return !(r && r.kind === kind && String(r.id) === id); });
      delete state.details[kind + ":" + id];
      showOverviewNotice({
        tone: "warning",
        title: "资料不存在或已不可用",
        body: "该资料可能已被删除、已到期清理，或不属于当前账户。列表已按最新状态更新。",
        announce: true
      }, true);
      silentSyncOverview(null);
      return;
    }

    if (status === 410 || code === "expired") {
      state.items = state.items.map(function (it) {
        if (it && it.kind === kind && String(it.id) === id) {
          var copy = {};
          Object.keys(it).forEach(function (k) { copy[k] = it[k]; });
          copy.status = "expired";
          delete copy.url;
          return copy;
        }
        return it;
      });
      state.reminders = state.reminders.filter(function (r) { return !(r && r.kind === kind && String(r.id) === id); });
      showOverviewNotice({
        tone: "warning",
        title: "资料已到期，不能续留",
        body: "该资料已超过 90 天留存期，不能续留、读取或处理。列表已更新为已到期状态，请查看影响后清理或等待后台清理。",
        announce: true
      }, true);
      silentSyncOverview(null);
      return;
    }

    if (status === 403 || code === "csrf_failed") {
      showOverviewNotice({
        tone: "warning",
        title: "安全校验失败，续留没有执行",
        body: "页面安全令牌已失效。正在刷新安全令牌，请稍后再次点击「续留 90 天」。",
        announce: true
      }, true);
      refreshCsrfOnly(function (ok) {
        if (state.currentView !== "overview") return;
        if (ok) {
          state.notice = {
            tone: "warning",
            title: "安全令牌已刷新",
            body: "请再次点击目标资料的「续留 90 天」。若仍失败，请刷新页面或重新登录。"
          };
          state.noticeFocus = false;
          renderOverviewSections();
          announce("安全令牌已刷新，请再次点击续留。");
        } else {
          state.notice = {
            tone: "danger",
            title: "安全令牌刷新失败",
            body: "请刷新页面后重试续留。",
            action: { label: "刷新页面", onClick: function () { window.location.reload(); } }
          };
          state.noticeFocus = true;
          renderOverviewSections();
          announce("安全令牌刷新失败，请刷新页面后重试。");
        }
      });
      return;
    }

    var uncertain = res.networkError || status === 503 || code === "retry";
    var message = uncertain
      ? "服务器暂时无法确认续留结果，当前到期时间可能尚未更新。请先刷新状态核对最新到期时间，再决定是否重试。"
      : (res.networkError ? "无法连接服务器，请检查网络后重试。" : errorMessage(res));
    showOverviewNotice({
      tone: "danger",
      title: uncertain ? "续留未确认" : "续留未完成",
      body: message,
      action: { label: "刷新状态", onClick: function () { onRefreshOverview(); } },
      announce: true
    }, true);
  }

  function refreshReceipt(kind, id, btn) {
    if (state.busy) return;
    if (KINDS.indexOf(kind) === -1 || !isId(id)) return;
    state.busy = "receipt:" + kind + ":" + id;
    if (btn) {
      btn.setAttribute("aria-busy", "true");
      btn.setAttribute("aria-disabled", "true");
      btn.textContent = "正在查询…";
    }
    api(kind + "/" + id + "/status/").then(function (res) {
      state.busy = null;
      if (state.currentView !== "overview") return;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && typeof res.data.status === "string") {
        var receipt = res.data;
        state.deletions = state.deletions.map(function (r) {
          return (r && r.kind === kind && String(r.id) === String(id)) ? receipt : r;
        });
        state.notice = {
          tone: "success",
          title: "处理状态已更新",
          body: receiptStatusText(receipt) + "。",
          announce: true
        };
        state.noticeFocus = true;
        renderOverviewSections();
        announce("处理状态已更新：" + receiptStatusText(receipt) + "。");
        return;
      }
      if (btn) {
        btn.removeAttribute("aria-busy");
        btn.removeAttribute("aria-disabled");
        btn.textContent = "刷新处理状态";
      }
      if (res.isJson && res.status === 404) {
        showOverviewNotice({
          tone: "warning",
          title: "未找到删除记录",
          body: "该记录不存在或不属于当前账户，当前回执保持不变。",
          action: { label: "刷新状态", onClick: function () { onRefreshOverview(); } },
          announce: true
        }, true);
        return;
      }
      var desc = describeError(res);
      showOverviewNotice({
        tone: "danger",
        title: "暂时无法查询处理状态",
        body: desc.message + " 当前回执保持不变。",
        action: {
          label: "重试",
          onClick: function () {
            var again = root.querySelector('[data-action="receipt-status"][data-kind="' + kind + '"][data-id="' + id + '"]');
            refreshReceipt(kind, id, again);
          }
        },
        announce: true
      }, true);
    });
  }

  /* ---------- impact preview + confirm ---------- */

  function openImpact(kind, id, trigger) {
    if (state.busy) return;
    if (KINDS.indexOf(kind) === -1 || !isId(id)) return;
    pushView({ view: "impact", kind: kind, id: String(id) }, trigger);
  }

  function openAccountImpact(trigger) {
    if (state.busy) return;
    pushView({ view: "account-impact" }, trigger);
  }

  function handleImpactLoadFailure(res, retryFn) {
    var code = errorCode(res);
    root.removeAttribute("aria-busy");
    if (res.networkError || res.status === 503 || code === "retry") {
      renderStateView({
        kicker: "数据与隐私",
        title: "暂时无法读取影响范围",
        body: errorMessage(res) + " 没有执行任何删除或修改。",
        code: code || null,
        actions: [
          { label: "重试", primary: true, onClick: retryFn },
          { label: "返回数据与隐私", onClick: goOverviewFresh }
        ]
      });
      return;
    }
    if (res.status === 403 || code === "csrf_failed") {
      renderStateView({
        kicker: "数据与隐私",
        title: "无法读取影响范围",
        body: "安全校验失败，未执行任何操作。请重试；若仍失败，请刷新页面或重新登录。",
        code: code || null,
        actions: [
          { label: "重试", primary: true, onClick: retryFn },
          { label: "返回数据与隐私", onClick: goOverviewFresh }
        ]
      });
      return;
    }
    renderStateView({
      kicker: "数据与隐私",
      title: "无法读取影响范围",
      body: errorMessage(res) + " 没有执行任何删除或修改。",
      code: code || null,
      actions: [
        { label: "重试", primary: true, onClick: retryFn },
        { label: "返回数据与隐私", onClick: goOverviewFresh }
      ]
    });
  }

  function loadImpactRoute(kind, id, opts) {
    opts = opts || {};
    state.currentView = "impact";
    if (KINDS.indexOf(kind) === -1 || !isId(id)) {
      renderNotFound("impact", "资料不存在或已不可用", "链接中的资料类型或编号无效。");
      return;
    }
    showViewLoading("正在读取影响范围…");
    var seq = ++state.viewSeq;
    Promise.all([api(kind + "/" + id + "/"), api(kind + "/" + id + "/impact/")]).then(function (pair) {
      if (seq !== state.viewSeq || state.currentView !== "impact") return;
      var detailRes = pair[0];
      var impactRes = pair[1];
      if (impactRes.status === 401 || detailRes.status === 401) return showAuthExpired();
      if (impactRes.isJson && impactRes.status === 404) {
        return renderNotFound("impact", "资料不存在或已不可用", "该资料可能已删除、已到期清理，或不属于当前账户。旧链接不会返回原正文。");
      }
      if (!impactRes.isJson) return showUnavailable(impactRes.status);
      if (!impactRes.ok) {
        return handleImpactLoadFailure(impactRes, function () { loadImpactRoute(kind, id, opts); });
      }
      var data = impactRes.data;
      if (!data || !data.impact || typeof data.impact !== "object" || !isToken(data.token)) {
        return handleImpactLoadFailure({ isJson: true, ok: false, status: impactRes.status, invalid: true }, function () { loadImpactRoute(kind, id, opts); });
      }
      if (typeof data.csrf_token === "string" && data.csrf_token) state.csrf = data.csrf_token;
      var detailData = null;
      if (detailRes.isJson && detailRes.ok && detailRes.data &&
          detailRes.data.kind === kind && String(detailRes.data.id) === String(id) &&
          detailRes.data.status === "active") {
        detailData = {
          title: typeof detailRes.data.title === "string" ? detailRes.data.title : null,
          category: typeof detailRes.data.category === "string" ? detailRes.data.category : null,
          job_id: detailRes.data.job_id,
          body_version: detailRes.data.body_version
        };
      }
      var fallback = findItem(kind, id);
      var label = deriveDetailLabel(kind, id, detailData || fallback || {});
      state.impact = {
        kind: kind,
        id: String(id),
        impact: data.impact,
        token: data.token,
        label: label,
        notice: opts.notice || null
      };
      renderImpactView();
    });
  }

  function loadAccountImpactRoute(opts) {
    opts = opts || {};
    state.currentView = "account-impact";
    showViewLoading("正在读取注销影响…");
    var seq = ++state.viewSeq;
    Promise.all([api("account/"), api("account/impact/")]).then(function (pair) {
      if (seq !== state.viewSeq || state.currentView !== "account-impact") return;
      var acctRes = pair[0];
      var impRes = pair[1];
      if (acctRes.status === 401 || impRes.status === 401) return showAuthExpired();
      if (!impRes.isJson) return showUnavailable(impRes.status);
      if (!impRes.ok) {
        return handleImpactLoadFailure(impRes, function () { loadAccountImpactRoute(opts); });
      }
      var data = impRes.data;
      if (!data || !data.impact || typeof data.impact !== "object" || !isToken(data.token)) {
        return handleImpactLoadFailure({ isJson: true, ok: false, status: impRes.status, invalid: true }, function () { loadAccountImpactRoute(opts); });
      }
      if (typeof data.csrf_token === "string" && data.csrf_token) state.csrf = data.csrf_token;
      if (isOkJson(acctRes) && typeof acctRes.data.csrf_token === "string" && acctRes.data.csrf_token) {
        state.csrf = acctRes.data.csrf_token;
      }
      state.impact = {
        kind: "account",
        id: data.impact.id !== undefined && data.impact.id !== null ? String(data.impact.id) : "",
        impact: data.impact,
        token: data.token,
        label: "当前账户",
        notice: opts.notice || null
      };
      renderImpactView();
    });
  }

  function draftRowText(row) {
    var parts = [];
    if (row.action === "review") {
      parts.push("保留为待复核草稿");
      if (hasLen(row.removed_positions)) {
        parts.push("移除正文段落：第 " + row.removed_positions.join("、") + " 段");
      } else {
        parts.push("正文段落全部保留");
      }
      if (hasLen(row.restored_positions)) {
        parts.push("第 " + row.restored_positions.join("、") + " 段恢复为仍有独立已确认依据的原句");
      }
      if (hasLen(row.approval_ids)) {
        parts.push("旧有效审批 " + row.approval_ids.length + " 项（" + formatIds(row.approval_ids) + "）将失效");
      } else {
        parts.push("当前没有有效审批");
      }
      if (hasLen(row.proposal_ids) || hasLen(row.generation_ids)) {
        parts.push("旧提案与生成记录将清除");
      }
    } else {
      parts.push("整版删除");
      if (hasLen(row.approval_ids)) parts.push("审批 " + row.approval_ids.length + " 项一并删除");
      if (hasLen(row.proposal_ids)) parts.push("提案 " + row.proposal_ids.length + " 条清除");
      if (hasLen(row.generation_ids)) parts.push("生成记录 " + row.generation_ids.length + " 条清除");
    }
    return "按岗草稿 #" + row.id + "（岗位 #" + row.job_id + " · 当前第 " + row.body_version + " 版）：" + parts.join("；") + "。";
  }

  function draftSection(imp) {
    var drafts = arr(imp.drafts);
    if (!drafts.length) return null;
    var reviewCount = drafts.filter(function (d) { return d && d.action === "review"; }).length;
    var deleteCount = drafts.length - reviewCount;
    var items = [];
    if (reviewCount && deleteCount) {
      items.push("共 " + drafts.length + " 份按岗草稿受影响：" + reviewCount + " 份保留为待复核草稿（旧审批失效），" + deleteCount + " 份整版删除。");
    } else if (reviewCount) {
      items.push("共 " + reviewCount + " 份按岗草稿受影响：保留为待复核草稿，旧审批失效，完成清理后需重新核对。");
    } else {
      items.push("共 " + deleteCount + " 份按岗草稿将被整版删除。");
    }
    drafts.forEach(function (row) {
      if (row && typeof row === "object") items.push(draftRowText(row));
    });
    return { title: "按岗草稿与旧审批", tone: reviewCount ? "warning" : "danger", items: items };
  }

  function cleanupSection() {
    return {
      title: "清理、备份与不可撤销",
      tone: "info",
      items: [
        "确认后会立即写入删除回执并撤销在线绑定；旧链接、旧表单和关联审批随即失效。",
        "事务提交后立即尝试物理删除文件；失败时回执标记为「文件清除重试中」，后台继续重试，不会显示为已清除。",
        "隔离备份最晚在删除后 30 天内清除，以删除回执的「最晚清除时间」为准。",
        "此操作不可撤销；已发送给模型、已交付或已另存的副本无法追回。"
      ]
    };
  }

  function relatedDataItem(kind, imp) {
    var parts = [];
    if (hasLen(imp.report_ids)) parts.push("岗位匹配报告 " + arr(imp.report_ids).length + " 份");
    if (hasLen(imp.selection_ids)) parts.push("显式选用 " + arr(imp.selection_ids).length + " 项");
    if (hasLen(imp.parse_consent_ids)) parts.push("事实解析授权 " + arr(imp.parse_consent_ids).length + " 项");
    if (hasLen(imp.match_consent_ids)) parts.push("匹配授权 " + arr(imp.match_consent_ids).length + " 项");
    if (hasLen(imp.rewrite_consent_ids)) parts.push("改写授权 " + arr(imp.rewrite_consent_ids).length + " 项");
    if (!parts.length) return null;
    return "关联的" + parts.join("、") + "将一并清除。";
  }

  function resumeSections(imp, label) {
    var sections = [];
    var deleted = [];
    deleted.push(label + " 的全部 " + arr(imp.resume_version_ids).length + " 个修订正文与标题将清除。");
    if ((imp.pdf_count || 0) > 0) {
      deleted.push("原始 PDF 文件 " + imp.pdf_count + " 个将从服务器私有存储与对应临时工作目录中删除。");
    } else {
      deleted.push("此原稿没有保存的 PDF 原件。");
    }
    sections.push({ title: "将删除的在线资料与文件", tone: "danger", items: deleted });

    var related = [];
    if (hasLen(imp.fact_ids)) {
      related.push("从此原稿提取的 " + arr(imp.fact_ids).length + " 项经历事实（" + formatIds(imp.fact_ids) + "）不会删除，仍按各自的 90 天时钟独立保留；但它们会失去原稿位置与原文引用。");
      related.push("原稿记录会保留为无正文、无文件、不可访问的来源占位，直到最后一项关联经历删除时才释放。");
    } else {
      related.push("没有经历事实引用此原稿，删除后不会保留来源占位记录。");
    }
    var rel = relatedDataItem("resume", imp);
    if (rel) related.push(rel);
    if (hasLen(imp.job_ids)) {
      related.push("关联目标岗位 JD " + arr(imp.job_ids).length + " 个（" + formatIds(imp.job_ids) + "）本身保留。");
    }
    sections.push({ title: "关联数据与保留项", tone: "info", items: related });
    sections.push(draftSection(imp));
    sections.push(cleanupSection());
    return sections.filter(Boolean);
  }

  function factSections(imp, label) {
    var sections = [];
    var deleted = [];
    if (hasLen(imp.fact_ids)) {
      var factIds = arr(imp.fact_ids);
      var idsText = factIds.slice(0, 8).map(function (id) { return "#" + id; }).join("、");
      if (factIds.length > 8) idsText += " 等 " + factIds.length + " 项";
      deleted.push("将删除的经历事实（" + idsText + "），包含目标事实与所有版本、显式选用。");
    } else {
      deleted.push("目标经历事实及其全部版本、显式选用将被删除。");
    }
    if (hasLen(imp.split_history_ids)) {
      deleted.push("受影响的事实历史版本 " + arr(imp.split_history_ids).length + " 个（" + formatIds(imp.split_history_ids) + "）会清理或扣除命中片段，旧确认与选用失效。");
    }
    deleted.push("该经历的追问回答副本与相关选用会一并清除。");
    sections.push({ title: "将删除的经历事实", tone: "danger", items: deleted });

    var revised = arr(imp.revised_fact_ids);
    var relatedFacts = arr(imp.related_fact_ids);
    var plainRelated = relatedFacts.filter(function (id) { return revised.indexOf(id) === -1; });
    if (revised.length || plainRelated.length) {
      var keep = [];
      if (revised.length) {
        keep.push("以下保留事实的当前版本含被删内容的混合片段：" + formatEntityIds(revised) + "。系统会扣除命中片段并生成待确认的新版，需要重新核对确认后才会用于匹配与改写。");
      }
      if (plainRelated.length) {
        keep.push("以下相关事实（" + formatEntityIds(plainRelated) + "）本身保留，但受影响的历史版本会清理命中片段，旧确认与选用失效；不影响其独立原句。");
      }
      sections.push({ title: "保留但受影响的事实", tone: "warning", items: keep });
    }

    var source = [];
    var blocks = imp.source_blocks && typeof imp.source_blocks === "object" && !Array.isArray(imp.source_blocks) ? imp.source_blocks : {};
    var blockKeys = Object.keys(blocks).sort(function (a, b) { return Number(a) - Number(b); });
    blockKeys.forEach(function (rev) {
      if (!hasLen(blocks[rev])) return;
      source.push("为阻止从原稿恢复已删内容，原稿修订 #" + rev + " 的对应行将被清除（行号按原修订从 1 开始）：" + formatBlockIds(blocks[rev]) + "。");
    });
    if (hasLen(imp.resume_ids)) {
      source.push("受影响原稿（" + formatIds(imp.resume_ids) + "）涉及 PDF 原件 " + (imp.pdf_count || 0) + " 个：PDF 无法逐行修改，将被移除，受影响原稿标题也会重置。");
      if (blockKeys.length) {
        source.push("若命中的是原稿当前修订中的行，服务器会生成新的修订号，使旧编辑表单无法恢复已删内容。");
      }
    } else if (hasLen(imp.resume_version_ids)) {
      source.push("受影响原稿修订：" + formatIds(imp.resume_version_ids) + "。");
    }
    var rel = relatedDataItem("fact", imp);
    if (rel) source.push(rel);
    if (hasLen(imp.job_ids)) {
      source.push("关联目标岗位 JD " + arr(imp.job_ids).length + " 个（" + formatIds(imp.job_ids) + "）本身保留。");
    }
    sections.push({ title: "原稿、关联数据与保留项", tone: "warning", items: source.length ? source : ["此经历没有关联原稿行、PDF 或在线报告。"] });
    sections.push(draftSection(imp));
    sections.push(cleanupSection());
    return sections.filter(Boolean);
  }

  function draftSections(imp, label) {
    var drafts = arr(imp.drafts);
    var target = null;
    for (var i = 0; i < drafts.length; i += 1) {
      if (drafts[i] && String(drafts[i].id) === String(imp.id)) { target = drafts[i]; break; }
    }
    if (!target && drafts.length) target = drafts[0];
    var items = [];
    items.push(label + " 将整版删除" + (target ? "（当前第 " + target.body_version + " 版）" : "") + "。");
    items.push("同一绑定的旧匹配报告、匹配授权、改写授权、审批、提案与生成记录将一并清除，旧工作台无法再创建或打开此草稿。");
    if (hasLen(imp.report_ids)) items.push("受影响匹配报告：" + formatIds(imp.report_ids) + "。");
    if (hasLen(imp.rewrite_consent_ids)) items.push("改写授权 " + arr(imp.rewrite_consent_ids).length + " 项将清除。");
    if (hasLen(imp.match_consent_ids)) items.push("匹配授权 " + arr(imp.match_consent_ids).length + " 项将清除。");
    if (hasLen(imp.job_ids)) items.push("目标岗位 JD（" + formatIds(imp.job_ids) + "）本身保留。");
    return [{ title: "将删除的按岗草稿", tone: "danger", items: items }, draftSection(imp), cleanupSection()].filter(Boolean);
  }

  function accountSections(imp, label) {
    var sections = [];
    var accountItems = [];
    accountItems.push("注销会立即退出全部登录会话，账户及用户名将被硬删除，无法再次登录，也不提供匿名查询。");
    if (imp.remove_model_config) accountItems.push("已保存的 BYO 模型配置与加密密钥将被删除。");
    if (hasLen(imp.intent_ids)) accountItems.push("求职意向 " + arr(imp.intent_ids).length + " 个将删除。");
    if (hasLen(imp.task_ids)) accountItems.push("后台岗位刷新任务 " + arr(imp.task_ids).length + " 个将删除；迟到的刷新结果会直接结束。");
    sections.push({ title: "账户、会话与配置", tone: "danger", items: accountItems });

    var dataItems = [];
    if (hasLen(imp.resume_ids)) dataItems.push("简历初稿 " + arr(imp.resume_ids).length + " 份（共 " + arr(imp.resume_version_ids).length + " 个版本）及 PDF 原件 " + (imp.pdf_count || 0) + " 个将删除。");
    if (hasLen(imp.fact_ids)) dataItems.push("经历事实 " + arr(imp.fact_ids).length + " 项及全部版本将删除。");
    if (hasLen(imp.drafts)) dataItems.push("按岗草稿 " + arr(imp.drafts).length + " 份将整版删除（含审批、提案与生成记录）。");
    if (hasLen(imp.report_ids)) dataItems.push("岗位匹配报告 " + arr(imp.report_ids).length + " 份将删除。");
    if (hasLen(imp.job_ids)) dataItems.push("目标岗位与 JD " + arr(imp.job_ids).length + " 个将删除。");
    if (hasLen(imp.selection_ids)) dataItems.push("显式选用 " + arr(imp.selection_ids).length + " 项将删除。");
    var consents = [];
    if (hasLen(imp.parse_consent_ids)) consents.push("事实解析授权 " + arr(imp.parse_consent_ids).length + " 项");
    if (hasLen(imp.match_consent_ids)) consents.push("匹配授权 " + arr(imp.match_consent_ids).length + " 项");
    if (hasLen(imp.rewrite_consent_ids)) consents.push("改写授权 " + arr(imp.rewrite_consent_ids).length + " 项");
    if (consents.length) dataItems.push(consents.join("、") + "将删除。");
    if (!dataItems.length) dataItems.push("当前没有在线的简历、经历事实、按岗草稿、报告或岗位数据。");
    sections.push({ title: "全部在线个人资料", tone: "danger", items: dataItems });

    sections.push(draftSection(imp));
    sections.push({
      title: "保留项与无法追回的内容",
      tone: "info",
      items: [
        "共享岗位来源闸门（SourceGate）、系统密钥与字库保留；其他账户不受影响。",
        "不归档身份、密钥、意向、岗位或共享系统资源。",
        "已发送给模型、已交付或已另存的副本无法追回。",
        "删除事务提交后立即尝试清除文件；失败时回执会显示「文件清除重试中」并继续重试。"
      ]
    });
    sections.push(cleanupSection());
    return sections.filter(Boolean);
  }

  function renderImpactBlock(section) {
    var block = el("div", { className: "impact-block" });
    var head = el("div", { className: "impact-head" });
    var toneLabel = section.tone === "danger" ? "高影响" : section.tone === "warning" ? "需注意" : section.tone === "ok" ? "保留" : "说明";
    var toneClass = section.tone === "danger" ? "status-danger" : section.tone === "warning" ? "status-warn" : section.tone === "ok" ? "status-ok" : "status-info";
    head.appendChild(el("span", { className: "status " + toneClass }, toneLabel));
    head.appendChild(el("strong", {}, section.title));
    block.appendChild(head);
    if (hasLen(section.items)) {
      var ul = el("ul", { className: "impact-list" });
      section.items.forEach(function (text) { ul.appendChild(el("li", {}, text)); });
      block.appendChild(ul);
    }
    return block;
  }

  function impactSections(kind, impact, label) {
    if (kind === "account") return accountSections(impact, label);
    if (kind === "resume") return resumeSections(impact, label);
    if (kind === "fact") return factSections(impact, label);
    return draftSections(impact, label);
  }

  function setImpactBusy(busy) {
    var form = viewEl.querySelector("[data-impact-form]");
    if (!form) return;
    var confirmBtn = form.querySelector('[data-action="confirm-delete"]');
    var cancelBtn = form.querySelector('[data-action="back"]');
    var checkbox = form.querySelector("[data-confirm-check]");
    [confirmBtn, cancelBtn, checkbox].forEach(function (node) {
      if (!node) return;
      if (busy) node.setAttribute("aria-disabled", "true");
      else node.removeAttribute("aria-disabled");
      if (node === checkbox) node.disabled = !!busy;
    });
    if (confirmBtn) {
      var isAccount = state.impact && state.impact.kind === "account";
      confirmBtn.setAttribute("aria-busy", busy ? "true" : "false");
      confirmBtn.textContent = busy ? "正在提交…" : (isAccount ? "确认永久注销账户" : "确认删除");
    }
  }

  function renderImpactView() {
    var imp = state.impact;
    if (!imp) return;
    var kind = imp.kind;
    var isAccount = kind === "account";
    clear(viewEl);
    state.overviewBuilt = false;
    loadingEl.hidden = true;
    viewEl.hidden = false;
    root.removeAttribute("aria-busy");

    var wrap = el("div", { className: "privacy-view", dataset: { view: "impact" } });
    wrap.appendChild(el("a", { className: "back-link privacy-back", href: CONFIG.overviewUrl, dataset: { action: "back" } }, isAccount ? "← 取消并返回" : "← 取消并返回"));

    var panel = el("section", { className: "card panel danger-panel privacy-impact", "aria-labelledby": "impact-heading" });
    panel.appendChild(el("p", { className: "kicker" }, (isAccount ? "注销前影响说明 · " : "删除前影响说明 · ") + (KIND_LABELS[kind] || kind)));
    var headingText = isAccount
      ? "注销账户「" + (CONFIG.username || "当前账户") + "」？"
      : "删除" + (imp.label || ((KIND_LABELS[kind] || kind) + " #" + imp.id)) + "？";
    var h = el("h2", { id: "impact-heading", className: "privacy-impact-title", tabindex: "-1" }, headingText);
    panel.appendChild(h);
    panel.appendChild(el("p", { className: "stage-note" }, "请先核对服务器计算的影响范围。确认后会立即执行，无法撤销；旧链接、旧表单和关联审批随即失效。确认前不会发送删除或注销请求。"));

    if (imp.notice) {
      var noticeBox = el("div", { className: "alert alert-info privacy-impact-notice", role: "status" });
      noticeBox.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, "i"));
      var nd = el("div", {});
      nd.appendChild(el("p", { className: "mb-0" }, imp.notice));
      noticeBox.appendChild(nd);
      panel.appendChild(noticeBox);
      imp.notice = null;
    }

    panel.appendChild(el("div", { className: "privacy-impact-error", dataset: { impactError: "1" } }));

    impactSections(kind, imp.impact, imp.label).forEach(function (section) {
      panel.appendChild(renderImpactBlock(section));
    });

    var form = el("form", { className: "privacy-confirm", dataset: { impactForm: "1" }, novalidate: "novalidate" });
    var checkLabel = el("label", { className: "checkbox-row privacy-confirm-check" });
    var checkbox = el("input", {
      type: "checkbox",
      id: "privacy-confirm-checkbox",
      "data-confirm-check": "1",
      "aria-describedby": "privacy-confirm-hint privacy-confirm-error"
    });
    checkLabel.appendChild(checkbox);
    checkLabel.appendChild(el("span", {},
      isAccount
        ? "我已阅读以上影响说明，确认永久注销账户「" + (CONFIG.username || "当前用户") + "」及其全部在线数据，并了解无法恢复。"
        : "我已核对以上影响范围，确认删除此资料及其关联在线数据，并了解无法撤销。"));
    form.appendChild(checkLabel);
    form.appendChild(el("p", { className: "small muted", id: "privacy-confirm-hint" },
      isAccount ? "勾选后可确认注销；注销会立即退出全部登录会话。" : "勾选后才能确认删除；确认前不会发送删除请求。"));
    form.appendChild(el("p", { className: "privacy-check-error", id: "privacy-confirm-error", "data-confirm-error": "1", role: "alert", hidden: "hidden" }));
    var actions = el("div", { className: "actions privacy-confirm-actions" });
    actions.appendChild(el("button", {
      type: "submit",
      className: "btn privacy-confirm-primary",
      dataset: { action: "confirm-delete" }
    }, isAccount ? "确认永久注销账户" : "确认删除"));
    actions.appendChild(el("button", {
      type: "button",
      className: "btn",
      "data-variant": "outline",
      dataset: { action: "back" }
    }, isAccount ? "取消，不注销" : "取消，不删除"));
    form.appendChild(actions);
    form.addEventListener("submit", submitImpactForm);
    checkbox.addEventListener("change", function () {
      if (checkbox.checked) {
        var err = form.querySelector("[data-confirm-error]");
        if (err) { err.hidden = true; err.textContent = ""; }
      }
    });
    panel.appendChild(form);
    wrap.appendChild(panel);
    viewEl.appendChild(wrap);
    focusEl(h);
  }

  function showImpactError(title, message, actions) {
    var slot = viewEl.querySelector("[data-impact-error]");
    if (!slot) return;
    clear(slot);
    var alert = el("div", { className: "alert alert-danger privacy-inline-error", role: "alert", tabindex: "-1" });
    alert.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, "!"));
    var body = el("div", {});
    body.appendChild(el("strong", {}, title));
    body.appendChild(el("p", { className: "mb-0" }, message));
    if (hasLen(actions)) {
      var acts = el("div", { className: "actions privacy-notice-actions" });
      actions.forEach(function (a) {
        var b = el("button", {
          type: "button",
          className: "btn",
          "data-variant": a.primary ? null : "outline",
          "data-size": "sm"
        }, a.label);
        if (typeof a.onClick === "function") b.addEventListener("click", a.onClick);
        acts.appendChild(b);
      });
      body.appendChild(acts);
    }
    alert.appendChild(body);
    slot.appendChild(alert);
    focusEl(alert);
    announce(title + "：" + message);
  }

  function reloadImpact() {
    if (!state.impact) return;
    var kind = state.impact.kind;
    var id = state.impact.id;
    if (kind === "account") loadAccountImpactRoute({ notice: "已重新读取最新注销影响，请核对后再次确认。" });
    else loadImpactRoute(kind, id, { notice: "已重新读取最新影响范围，请核对后再次确认。" });
  }

  function checkStatusThenHandle(kind, id) {
    if (state.busy) return;
    state.busy = "status-check:" + kind + ":" + id;
    var isAccount = kind === "account";
    api(isAccount ? "account/" : kind + "/" + id + "/status/").then(function (res) {
      state.busy = null;
      if (state.currentView === "account-impact" && kind === "account") {
        if (res.status === 401) {
          renderStateView({
            kicker: "会话已失效",
            title: "无法确认注销是否完成",
            body: "当前登录会话已失效，账户可能已注销或会话已过期。为避免误导，页面不会显示成功或失败结论，请重新登录核对。",
            actions: [{ label: "重新登录", primary: true, href: loginUrlWithNext() }]
          });
          return;
        }
        if (res.isJson && res.ok && res.data && res.data.status === "active") {
          loadAccountImpactRoute({ notice: "上次注销请求未完成，已重新读取最新注销影响，请核对后再次确认。" });
          return;
        }
        showImpactError("仍无法确认注销结果", "暂时无法查询账户状态，请稍后重试；没有显示模拟结果。", [
          { label: "再次查询", primary: true, onClick: function () { checkStatusThenHandle("account", id); } },
          { label: "重新加载影响预览", onClick: reloadImpact }
        ]);
        return;
      }
      if (state.currentView !== "impact") return;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && typeof res.data.status === "string") {
        if (state.impact && state.impact.kind === kind && String(state.impact.id) === String(id)) {
          handleDeleteSuccess(res.data);
        }
        return;
      }
      if (res.isJson && res.status === 404) {
        loadImpactRoute(kind, id, { notice: "上次删除请求未完成，且没有找到删除回执。已重新读取最新影响范围，请核对后再次确认。" });
        return;
      }
      showImpactError("仍无法确认删除结果", "暂时无法查询删除状态，请稍后重试；没有显示模拟成功。", [
        { label: "再次查询最新状态", primary: true, onClick: function () { checkStatusThenHandle(kind, id); } },
        { label: "重新加载影响预览", onClick: reloadImpact }
      ]);
    });
  }

  function handleDeleteError(res) {
    var status = res.status;
    var code = errorCode(res);
    if (status === 401 || code === "login_required") return showAuthExpired();
    if (status === 404 || code === "not_found") {
      renderNotFound("impact", "资料不存在或已不可用", "该资料可能已被删除、已到期清理，或不属于当前账户。旧链接不会返回原正文。");
      return;
    }
    if (status === 410 || code === "expired") {
      showImpactError("资料已到期，操作未执行", "该资料已超过 90 天留存期，不能续留、读取或处理。请返回列表查看最新状态。", [
        { label: "返回数据与隐私", primary: true, onClick: goOverviewFresh },
        { label: "重新加载影响预览", onClick: reloadImpact }
      ]);
      return;
    }
    if (status === 409 || code === "impact_changed") {
      showImpactError("影响范围已变化", errorMessage(res) + " 请重新加载最新影响范围并再次核对确认。", [
        { label: "重新加载影响预览", primary: true, onClick: reloadImpact }
      ]);
      return;
    }
    if (status === 403 || code === "csrf_failed") {
      showImpactError("安全校验失败，操作没有执行", "页面安全令牌已失效。请刷新安全令牌后重试，或重新加载影响预览。", [
        { label: "刷新安全令牌并重试", primary: true, onClick: refreshCsrfAndRetryDelete },
        { label: "重新加载影响预览", onClick: reloadImpact }
      ]);
      return;
    }
    if (res.networkError || status === 503 || code === "retry") {
      showImpactError("操作未完成，删除结果未确认", "服务器暂时无法完成删除或网络中断，没有显示成功。请先查询最新状态，再决定是否重试。", [
        { label: "查询最新状态", primary: true, onClick: function () { if (state.impact) checkStatusThenHandle(state.impact.kind, state.impact.id); } },
        { label: "重新加载影响预览", onClick: reloadImpact }
      ]);
      return;
    }
    if (status === 400 || code === "confirmation_required" || code === "invalid_request") {
      showImpactError("确认未通过", errorMessage(res) + " 请重新加载影响范围并再次明确确认。", [
        { label: "重新加载影响预览", primary: true, onClick: reloadImpact }
      ]);
      return;
    }
    showImpactError("删除未完成", errorMessage(res) + " 操作没有完成，请重新加载影响预览后再试。", [
      { label: "重新加载影响预览", primary: true, onClick: reloadImpact }
    ]);
  }

  function submitImpactForm(event) {
    event.preventDefault();
    if (!state.impact || state.busy) return;
    var form = event.currentTarget;
    var check = form.querySelector("[data-confirm-check]");
    var err = form.querySelector("[data-confirm-error]");
    if (!check || !check.checked) {
      if (err) {
        err.textContent = "请先勾选确认，表示已核对影响范围。";
        err.hidden = false;
      }
      if (check) focusEl(check);
      return;
    }
    if (err) { err.hidden = true; err.textContent = ""; }
    var kind = state.impact.kind;
    var id = state.impact.id;
    var token = state.impact.token;
    var isAccount = kind === "account";
    var path = isAccount ? "account/close/" : kind + "/" + id + "/delete/";
    state.busy = "confirm:" + kind + ":" + id;
    setImpactBusy(true);
    var seq = state.viewSeq;
    api(path, { method: "POST", body: { confirm: true, token: token } }).then(function (res) {
      if (seq !== state.viewSeq) return;
      state.busy = null;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && typeof res.data.status === "string" &&
          ((isAccount && res.data.kind === "account") || (!isAccount && res.data.kind === kind && String(res.data.id) === String(id)))) {
        handleDeleteSuccess(res.data);
        return;
      }
      setImpactBusy(false);
      handleDeleteError(res);
    });
  }

  function refreshCsrfAndRetryDelete() {
    if (!state.impact || state.busy) return;
    var kind = state.impact.kind;
    var id = state.impact.id;
    var token = state.impact.token;
    var seq = state.viewSeq;
    state.busy = "csrf-retry";
    api("").then(function (res) {
      if (state.viewSeq !== seq) return;
      state.busy = null;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && typeof res.data.csrf_token === "string" && res.data.csrf_token) {
        state.csrf = res.data.csrf_token;
        var isAccount = kind === "account";
        var path = isAccount ? "account/close/" : kind + "/" + id + "/delete/";
        state.busy = "confirm:" + kind + ":" + id;
        setImpactBusy(true);
        api(path, { method: "POST", body: { confirm: true, token: token } }).then(function (retryRes) {
          if (state.viewSeq !== seq) return;
          state.busy = null;
          if (retryRes.status === 401) return showAuthExpired();
          if (retryRes.isJson && retryRes.ok && retryRes.data && typeof retryRes.data.status === "string" &&
              ((isAccount && retryRes.data.kind === "account") || (!isAccount && retryRes.data.kind === kind && String(retryRes.data.id) === String(id)))) {
            handleDeleteSuccess(retryRes.data);
            return;
          }
          setImpactBusy(false);
          handleDeleteError(retryRes);
        });
        return;
      }
      setImpactBusy(false);
      showImpactError("安全令牌刷新失败", "无法刷新安全令牌，操作没有执行。请重新加载影响预览或刷新页面后重试。", [
        { label: "重新加载影响预览", primary: true, onClick: reloadImpact }
      ]);
    });
  }

  /* ---------- result view ---------- */

  function handleDeleteSuccess(receipt) {
    var imp = state.impact;
    if (!imp) return;
    var kind = imp.kind;
    var id = imp.id;
    var label = imp.label;
    var impact = imp.impact;
    state.busy = null;
    state.notice = null;
    state.noticeFocus = false;
    if (kind === "account") {
      state.items = [];
      state.reminders = [];
      state.deletions = [];
      state.details = Object.create(null);
      state.labels = Object.create(null);
      state.overviewBuilt = false;
      state.closed = true;
      state.accountReceipt = receipt;
      state.impact = null;
      state.result = null;
      history.replaceState({ cl: true, from: null }, "", CONFIG.overviewUrl + "?view=account-closed");
      state.currentView = "account-closed";
      clear(viewEl);
      loadingEl.hidden = true;
      viewEl.hidden = false;
      scrollViewTop();
      renderAccountClosedView(receipt);
      announce("账户已注销，全部登录会话已失效。");
      return;
    }
    state.result = { kind: kind, id: String(id), label: label, receipt: receipt, impact: impact };
    state.impact = null;
    state.items = state.items.filter(function (it) { return !(it && it.kind === kind && String(it.id) === String(id)); });
    state.reminders = state.reminders.filter(function (r) { return !(r && r.kind === kind && String(r.id) === String(id)); });
    delete state.details[kind + ":" + id];
    delete state.labels[kind + ":" + id];
    var prior = state.deletions.filter(function (r) { return !(r && r.kind === kind && String(r.id) === String(id)); });
    prior.unshift(receipt);
    state.deletions = prior;
    state.overviewBuilt = false;
    history.replaceState(
      { cl: true, from: (history.state && history.state.cl && history.state.from) || null },
      "",
      buildUrl({ view: "result", kind: kind, id: id })
    );
    state.currentView = "result";
    clear(viewEl);
    loadingEl.hidden = true;
    viewEl.hidden = false;
    scrollViewTop();
    renderResultView();
    announce("删除回执已生成：" + receiptStatusText(receipt) + "。");
  }

  function buildResultImpactSummary(kind, impact) {
    var wrap = el("div", { className: "privacy-impact-summary" });
    var any = false;
    var drafts = arr(impact.drafts).filter(function (d) { return d && d.action === "review"; });
    if (drafts.length) {
      any = true;
      wrap.appendChild(el("h3", {}, "保留为待复核的按岗草稿"));
      wrap.appendChild(el("p", { className: "small muted" }, "以下草稿正文已保留并与旧匹配、工作台和终审脱钩，旧审批已失效；需要你回来复核后才能继续用于改写与终审。"));
      var list = el("div", { className: "privacy-review-list" });
      drafts.forEach(function (row) {
        var card = el("article", { className: "card-quiet privacy-review-item", dataset: { key: "review:" + row.id } });
        var head = el("div", { className: "between privacy-review-head" });
        head.appendChild(el("strong", {}, "按岗草稿 #" + row.id + "（岗位 #" + row.job_id + " · 删除前第 " + row.body_version + " 版）"));
        head.appendChild(el("span", { className: "badge badge-success" }, "待复核"));
        card.appendChild(head);
        var bits = [];
        if (hasLen(row.removed_positions)) bits.push("移除正文段落：第 " + row.removed_positions.join("、") + " 段");
        else bits.push("正文段落全部保留");
        if (hasLen(row.restored_positions)) bits.push("第 " + row.restored_positions.join("、") + " 段恢复为独立已确认原句");
        if (hasLen(row.approval_ids)) bits.push("旧审批 " + row.approval_ids.length + " 项失效");
        else bits.push("无有效旧审批");
        card.appendChild(el("p", { className: "small mb-0" }, bits.join("；") + "。"));
        var acts = el("div", { className: "actions" });
        acts.appendChild(el("button", {
          type: "button",
          className: "btn",
          "data-variant": "outline",
          "data-size": "sm",
          dataset: { action: "draft-view", id: String(row.id) }
        }, "查看剩余正文"));
        acts.appendChild(el("a", { className: "btn", "data-variant": "ghost", "data-size": "sm", href: CONFIG.rewritingUrl }, "返回按岗版本重新开始"));
        card.appendChild(acts);
        list.appendChild(card);
      });
      wrap.appendChild(list);
    }

    var retained = el("div", { className: "privacy-retained" });
    var retainedItems = [];
    if (kind === "resume" && hasLen(impact.fact_ids)) {
      retainedItems.push("经历事实 " + formatIds(impact.fact_ids) + " 保留，仍按各自 90 天时钟到期；已失去原稿位置与原文引用，如需继续使用可在经历档案中核对并重新选用。");
    }
    if (kind === "fact") {
      var revised = arr(impact.revised_fact_ids);
      var related = arr(impact.related_fact_ids).filter(function (id) { return revised.indexOf(id) === -1; });
      if (revised.length) retainedItems.push("以下保留事实当前版本已移除被删片段并生成待确认新版，需要重新核对确认后才会用于匹配与改写：" + formatIds(revised) + "。");
      if (related.length) retainedItems.push("以下保留事实已清理受影响的历史版本，旧确认与选用失效，独立原句仍保留：" + formatIds(related) + "。");
    }
    if (retainedItems.length) {
      any = true;
      retained.appendChild(el("h3", { className: "small", style: null }, "保留但受影响的内容"));
      var ul = el("ul", {});
      retainedItems.forEach(function (text) { ul.appendChild(el("li", {}, text)); });
      retained.appendChild(ul);
      wrap.appendChild(retained);
    }
    return any ? wrap : null;
  }

  function renderResultView() {
    var result = state.result;
    if (!result) return;
    var receipt = result.receipt;
    var kind = result.kind;
    var st = receiptStatus(receipt);
    clear(viewEl);
    loadingEl.hidden = true;
    viewEl.hidden = false;
    root.removeAttribute("aria-busy");

    var wrap = el("div", { className: "privacy-view", dataset: { view: "result" } });
    wrap.appendChild(el("a", { className: "back-link privacy-back", href: CONFIG.overviewUrl, dataset: { action: "back" } }, "← 返回数据与隐私"));
    var panel = el("section", { className: "card panel privacy-result", "aria-labelledby": "result-heading" });
    panel.appendChild(el("p", { className: "kicker" }, "删除回执 · " + (KIND_LABELS[kind] || kind)));
    var title;
    if (kind === "draft" && !st.pending && !st.backupPending) title = "按岗草稿已删除";
    else if (st.pending) title = "在线内容已清除，文件清除重试中";
    else if (st.backupPending) title = "在线内容已清除，隔离备份待清除";
    else title = "删除完成";
    var h = el("h2", { id: "result-heading", className: "privacy-result-title", tabindex: "-1" }, title);
    panel.appendChild(h);
    panel.appendChild(el("p", { className: "stage-note" }, "对象：" + result.label + "。旧链接、旧表单与关联审批已失效。"));

    var banner = el("div", { className: "alert " + (st.done ? "alert-success" : "alert-warning") + " privacy-result-banner", role: "status" });
    banner.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, st.done ? "✓" : "!"));
    var bdiv = el("div", {});
    if (st.pending) {
      bdiv.appendChild(el("p", { className: "mb-0" }, "在线内容、标题与引用绑定已清除，旧链接不再返回内容。部分文件暂未能从服务器删除，后台会继续重试；在状态显示为已清除前不会当作完全清除。"));
    } else if (st.backupPending) {
      bdiv.appendChild(el("p", { className: "mb-0" }, "在线内容、文件与引用绑定已清除，旧链接不再返回内容。隔离备份尚未标记清除，最晚将在 " + formatDateTime(receipt.purge_by) + " 前由后台清除。"));
    } else {
      bdiv.appendChild(el("p", { className: "mb-0" }, "在线内容、文件与隔离备份均已清除，旧链接不再返回内容。此操作已完成。"));
    }
    banner.appendChild(bdiv);
    panel.appendChild(banner);

    var kv = el("dl", { className: "privacy-kv privacy-kv--detail" });
    kv.appendChild(kvPair("删除对象", (KIND_LABELS[kind] || kind) + " #" + result.id));
    kv.appendChild(kvPair("删除时间", formatDateTime(receipt.deleted_at)));
    kv.appendChild(kvPair("回执状态", st.pending ? "文件清除重试中（files_pending）" : "在线已删除（deleted）"));
    kv.appendChild(kvPair("备份状态", st.backupPending ? "隔离备份待清除（isolated）" : "备份已清除（purged）"));
    kv.appendChild(kvPair("最晚清除时间", formatDateTime(receipt.purge_by)));
    panel.appendChild(kv);

    if (result.impact && typeof result.impact === "object") {
      var summary = buildResultImpactSummary(kind, result.impact);
      if (summary) panel.appendChild(summary);
    }

    panel.appendChild(el("div", { dataset: { resultError: "1" } }));

    var busy = state.busy === "result-status:" + kind + ":" + result.id;
    var actions = el("div", { className: "actions privacy-result-actions" });
    actions.appendChild(el("button", {
      type: "button",
      className: "btn",
      "data-variant": "outline",
      dataset: { action: "result-status" },
      "aria-busy": busy ? "true" : null,
      "aria-disabled": busy ? "true" : null
    }, busy ? "正在查询…" : "刷新处理状态"));
    panel.appendChild(actions);
    panel.appendChild(el("p", { className: "small muted privacy-result-note" }, "已发送给模型、已交付或已另存的副本无法追回。后台任务不会通知外部系统，其他账户不受影响。"));

    wrap.appendChild(panel);
    viewEl.appendChild(wrap);
    focusEl(h);
  }

  function renderResultError(title, message, retryFn) {
    var slot = viewEl.querySelector("[data-result-error]");
    if (!slot) return;
    clear(slot);
    var alert = el("div", { className: "alert alert-danger privacy-inline-error", role: "alert", tabindex: "-1" });
    alert.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, "!"));
    var body = el("div", {});
    body.appendChild(el("strong", {}, title));
    body.appendChild(el("p", { className: "mb-0" }, message));
    if (typeof retryFn === "function") {
      var acts = el("div", { className: "actions privacy-notice-actions" });
      var b = el("button", { type: "button", className: "btn", "data-variant": "outline", "data-size": "sm" }, "重试查询");
      b.addEventListener("click", retryFn);
      acts.appendChild(b);
      body.appendChild(acts);
    }
    alert.appendChild(body);
    slot.appendChild(alert);
    focusEl(alert);
    announce(title + "：" + message);
  }

  function refreshResultStatus() {
    if (!state.result || state.busy) return;
    var result = state.result;
    var kind = result.kind;
    var id = result.id;
    var busyKey = "result-status:" + kind + ":" + id;
    state.busy = busyKey;
    var btn = viewEl.querySelector('[data-action="result-status"]');
    if (btn) {
      btn.setAttribute("aria-busy", "true");
      btn.setAttribute("aria-disabled", "true");
      btn.textContent = "正在查询…";
    }
    api(kind + "/" + id + "/status/").then(function (res) {
      state.busy = null;
      if (state.currentView !== "result") return;
      if (res.status === 401) return showAuthExpired();
      if (res.isJson && res.ok && res.data && typeof res.data.status === "string") {
        if (!state.result || state.result.kind !== kind || String(state.result.id) !== String(id)) return;
        state.result.receipt = res.data;
        state.deletions = state.deletions.map(function (r) {
          return (r && r.kind === kind && String(r.id) === String(id)) ? res.data : r;
        });
        renderResultView();
        var rb = viewEl.querySelector('[data-action="result-status"]');
        if (rb) focusEl(rb, true);
        announce("处理状态已更新：" + receiptStatusText(res.data) + "。");
        return;
      }
      if (btn) {
        btn.removeAttribute("aria-busy");
        btn.removeAttribute("aria-disabled");
        btn.textContent = "刷新处理状态";
      }
      if (res.isJson && res.status === 404) {
        renderResultError("未找到删除记录", "无法查询处理状态：该删除记录不存在或不属于当前账户。", refreshResultStatus);
        return;
      }
      var desc = describeError(res);
      renderResultError("暂时无法查询处理状态", desc.message + " 当前回执状态保持不变，请稍后重试。", refreshResultStatus);
    });
  }

  function loadResultRoute(kind, id) {
    state.currentView = "result";
    if (KINDS.indexOf(kind) === -1 || !isId(id)) {
      renderNotFound("result", "未找到删除记录", "链接中的删除记录类型或编号无效。");
      return;
    }
    showViewLoading("正在读取删除回执…");
    var seq = ++state.viewSeq;
    var existing = (state.result && state.result.kind === kind && String(state.result.id) === String(id)) ? state.result : null;
    api(kind + "/" + id + "/status/").then(function (res) {
      if (seq !== state.viewSeq || state.currentView !== "result") return;
      if (res.status === 401) return showAuthExpired();
      if (!res.isJson) return showUnavailable(res.status);
      if (res.status === 404) {
        return renderNotFound("result", "未找到删除记录", "该资料尚未删除、记录已不存在，或不属于当前账户。");
      }
      if (!res.ok) {
        var code = errorCode(res);
        if (res.status === 503 || code === "retry") {
          renderStateView({
            kicker: "数据与隐私",
            title: "暂时无法读取删除回执",
            body: errorMessage(res),
            code: code || null,
            actions: [
              { label: "重试", primary: true, onClick: function () { loadResultRoute(kind, id); } },
              { label: "返回数据与隐私", onClick: goOverviewFresh }
            ]
          });
          return;
        }
        renderStateView({
          kicker: "数据与隐私",
          title: "无法读取删除回执",
          body: errorMessage(res),
          code: code || null,
          actions: [{ label: "返回数据与隐私", primary: true, onClick: goOverviewFresh }]
        });
        return;
      }
      if (!res.data || typeof res.data.status !== "string") {
        renderStateView({
          kicker: "数据与隐私",
          title: "无法读取删除回执",
          body: "服务器返回的删除回执格式不符合预期。",
          actions: [{ label: "返回数据与隐私", primary: true, onClick: goOverviewFresh }]
        });
        return;
      }
      var label = existing
        ? existing.label
        : (state.labels[kind + ":" + id] || ((KIND_LABELS[kind] || kind) + " #" + id));
      state.result = {
        kind: kind,
        id: String(id),
        label: label,
        receipt: res.data,
        impact: existing ? existing.impact : null
      };
      renderResultView();
    });
  }

  /* ---------- retained draft view ---------- */

  function openDraft(id, trigger) {
    if (state.busy) return;
    if (!isId(id)) return;
    pushView({ view: "draft", id: String(id) }, trigger);
  }

  function renderDraftView(data) {
    clear(viewEl);
    loadingEl.hidden = true;
    viewEl.hidden = false;
    root.removeAttribute("aria-busy");
    var fromResult = !!(history.state && history.state.cl && history.state.from === "result");
    var wrap = el("div", { className: "privacy-view", dataset: { view: "draft" } });
    wrap.appendChild(el("a", {
      className: "back-link privacy-back",
      href: CONFIG.overviewUrl,
      dataset: { action: "back" }
    }, fromResult ? "← 返回删除回执" : "← 返回数据与隐私"));

    var panel = el("section", { className: "card panel privacy-draft", "aria-labelledby": "draft-heading" });
    panel.appendChild(el("p", { className: "kicker" }, "按岗草稿 · 待复核"));
    var h = el("h2", { id: "draft-heading", className: "privacy-result-title", tabindex: "-1" }, "待复核草稿 #" + data.id);
    panel.appendChild(h);
    var badges = el("div", { className: "cluster privacy-badges" });
    badges.appendChild(el("span", { className: "badge badge-success" }, "待复核"));
    badges.appendChild(el("span", { className: "badge badge-gray" }, "已脱钩"));
    panel.appendChild(badges);

    var kv = el("dl", { className: "privacy-kv privacy-kv--detail" });
    kv.appendChild(kvPair("岗位", "#" + (data.job_id !== undefined && data.job_id !== null ? data.job_id : "—")));
    kv.appendChild(kvPair("版本", "第 " + (data.body_version !== undefined && data.body_version !== null ? data.body_version : "—") + " 版（脱钩清理后版本）"));
    if (data.last_used_at) kv.appendChild(kvPair("最近有效活动", formatDateTime(data.last_used_at)));
    if (data.expires_at) kv.appendChild(kvPair("到期时间", formatDateTime(data.expires_at)));
    if (data.status) kv.appendChild(kvPair("状态", data.status === "active" ? "活跃（可查看保留正文）" : String(data.status)));
    panel.appendChild(kv);
    panel.appendChild(el("p", { className: "small muted" }, "此草稿已与旧匹配、工作台和终审脱钩，旧审批已失效；下方仅为服务器当前返回的保留正文。重新开始按岗改写会生成新的版本与审批记录。"));

    var bodyText = typeof data.remaining_text === "string" ? data.remaining_text : "";
    var pre = el("pre", {
      className: "privacy-remaining-text",
      tabindex: "0",
      "aria-label": "保留的按岗草稿正文"
    }, bodyText || "（保留正文为空）");
    panel.appendChild(pre);

    var actions = el("div", { className: "actions privacy-result-actions" });
    actions.appendChild(el("a", { className: "btn", href: CONFIG.rewritingUrl }, "返回按岗版本重新开始"));
    panel.appendChild(actions);
    wrap.appendChild(panel);
    viewEl.appendChild(wrap);
    focusEl(h);
  }

  function loadDraftRoute(id) {
    state.currentView = "draft";
    if (!isId(id)) {
      renderNotFound("draft", "资料不存在或已不可用", "草稿编号无效，旧链接不会显示原正文。");
      return;
    }
    showViewLoading("正在读取保留草稿…");
    var seq = ++state.viewSeq;
    api("draft/" + id + "/").then(function (res) {
      if (seq !== state.viewSeq || state.currentView !== "draft") return;
      if (res.status === 401) return showAuthExpired();
      if (!res.isJson) return showUnavailable(res.status);
      if (res.status === 404) {
        return renderNotFound("draft", "资料不存在或已不可用", "该按岗草稿可能已删除、已到期清理，或不属于当前账户。旧链接不会显示原正文。");
      }
      if (!res.ok) {
        var code = errorCode(res);
        if (res.status === 503 || code === "retry") {
          renderStateView({
            kicker: "数据与隐私",
            title: "暂时无法读取保留草稿",
            body: errorMessage(res),
            code: code || null,
            actions: [
              { label: "重试", primary: true, onClick: function () { loadDraftRoute(id); } },
              { label: "返回数据与隐私", onClick: goOverviewFresh }
            ]
          });
          return;
        }
        renderStateView({
          kicker: "数据与隐私",
          title: "无法读取保留草稿",
          body: errorMessage(res),
          code: code || null,
          actions: [{ label: "返回数据与隐私", primary: true, onClick: goOverviewFresh }]
        });
        return;
      }
      var data = res.data;
      if (!data || (data.kind && data.kind !== "draft")) {
        return renderNotFound("draft", "资料不存在或已不可用", "未找到有效的按岗草稿。");
      }
      if (data.status === "expired") {
        renderStateView({
          kicker: "按岗草稿 · 已到期",
          title: "草稿已到期",
          body: "该按岗草稿已到期，不能再读取、续留或处理。旧链接不会显示原正文。",
          actions: [{ label: "返回数据与隐私", primary: true, onClick: goOverviewFresh }]
        });
        return;
      }
      if (Object.prototype.hasOwnProperty.call(data, "remaining_text") && typeof data.remaining_text === "string") {
        renderDraftView(data);
        return;
      }
      if (data.status === "active") {
        renderStateView({
          kicker: "按岗草稿 · 未脱钩",
          title: "没有保留的脱钩正文",
          body: "该草稿尚未脱钩，不提供单独的保留正文。请前往按岗版本页面查看当前正文与审批。",
          actions: [
            { label: "打开按岗版本", primary: true, href: CONFIG.rewritingUrl },
            { label: "返回数据与隐私", onClick: goOverviewFresh }
          ]
        });
        return;
      }
      renderNotFound("draft", "资料不存在或已不可用", "未找到可查看的保留草稿。旧链接不会显示原正文。");
    });
  }

  /* ---------- account closed view ---------- */

  function renderAccountClosedView(receipt) {
    var st = receiptStatus(receipt);
    clear(viewEl);
    loadingEl.hidden = true;
    viewEl.hidden = false;
    root.removeAttribute("aria-busy");
    var wrap = el("div", { className: "privacy-view", dataset: { view: "account-closed" } });
    var panel = el("section", { className: "card panel privacy-result", "aria-labelledby": "account-closed-heading" });
    panel.appendChild(el("p", { className: "kicker" }, "账户注销回执"));
    var title = st.pending ? "账户已注销，文件清除重试中" : "账户已注销";
    var h = el("h2", { id: "account-closed-heading", className: "privacy-result-title", tabindex: "-1" }, title);
    panel.appendChild(h);
    panel.appendChild(el("p", { className: "stage-note" }, "账户及其全部在线个人资料已清除，所有登录会话已立即失效，不提供匿名查询。"));

    var banner = el("div", { className: "alert " + (st.pending ? "alert-warning" : "alert-success") + " privacy-result-banner", role: "status" });
    banner.appendChild(el("span", { className: "alert-icon", "aria-hidden": "true" }, st.pending ? "!" : "✓"));
    var bdiv = el("div", {});
    if (st.pending) {
      bdiv.appendChild(el("p", { className: "mb-0" }, "在线资料与绑定已清除；部分文件暂未能从服务器删除，后台会继续重试，在状态显示为已清除前不会当作完全清除。"));
    } else if (st.backupPending) {
      bdiv.appendChild(el("p", { className: "mb-0" }, "在线资料与文件已清除；隔离备份尚未标记清除，最晚将在 " + formatDateTime(receipt.purge_by) + " 前由后台清除。"));
    } else {
      bdiv.appendChild(el("p", { className: "mb-0" }, "账户、在线资料、文件与隔离备份均已清除。"));
    }
    banner.appendChild(bdiv);
    panel.appendChild(banner);

    var kv = el("dl", { className: "privacy-kv privacy-kv--detail" });
    kv.appendChild(kvPair("注销时间", formatDateTime(receipt.deleted_at)));
    kv.appendChild(kvPair("回执状态", st.pending ? "文件清除重试中（files_pending）" : "在线已删除（deleted）"));
    kv.appendChild(kvPair("备份状态", st.backupPending ? "隔离备份待清除（isolated）" : "备份已清除（purged）"));
    kv.appendChild(kvPair("最晚清除时间", formatDateTime(receipt.purge_by)));
    panel.appendChild(kv);
    panel.appendChild(el("p", { className: "small muted" }, "此操作不可撤销。已发送给模型、已交付或已另存的副本无法追回。共享岗位来源闸门、系统密钥与字库按规则保留。"));

    var actions = el("div", { className: "actions privacy-result-actions" });
    actions.appendChild(el("a", { className: "btn", href: loginUrlWithNext() }, "重新登录"));
    panel.appendChild(actions);
    wrap.appendChild(panel);
    viewEl.appendChild(wrap);
    focusEl(h);
  }

  /* ---------- overview focus restore ---------- */

  function restoreOverviewState(restore) {
    if (!restore) return;
    if (typeof restore.scroll === "number") {
      try { window.scrollTo(0, restore.scroll); } catch (e) { /* ignore */ }
    }
    var target = null;
    if (restore.focus && restore.focus.key && restore.focus.action) {
      target = root.querySelector('[data-key="' + restore.focus.key + '"] [data-action="' + restore.focus.action + '"]');
    }
    if (!target && restore.focus && restore.focus.action) {
      target = root.querySelector('[data-action="' + restore.focus.action + '"]');
    }
    if (target) {
      focusEl(target, true);
      return;
    }
    viewEl.setAttribute("tabindex", "-1");
    focusEl(viewEl, true);
  }

  /* ---------- events ---------- */

  root.addEventListener("click", function (event) {
    var target = event.target && event.target.closest ? event.target.closest("[data-action]") : null;
    if (!target || !root.contains(target)) return;
    var action = target.getAttribute("data-action");
    if (state.busy) {
      if (action) event.preventDefault();
      return;
    }
    if (action === "back") { event.preventDefault(); onBack(event); return; }
    if (action === "refresh") {
      event.preventDefault();
      if (state.currentView === "overview") onRefreshOverview();
      else goOverviewFresh();
      return;
    }
    if (action === "renew") {
      event.preventDefault();
      var item = findItem(target.getAttribute("data-kind"), target.getAttribute("data-id"));
      if (item) onRenew(item);
      return;
    }
    if (action === "delete") {
      event.preventDefault();
      openImpact(target.getAttribute("data-kind"), target.getAttribute("data-id"), target);
      return;
    }
    if (action === "account-impact") {
      event.preventDefault();
      openAccountImpact(target);
      return;
    }
    if (action === "receipt-status") {
      event.preventDefault();
      refreshReceipt(target.getAttribute("data-kind"), target.getAttribute("data-id"), target);
      return;
    }
    if (action === "draft-view") {
      event.preventDefault();
      openDraft(target.getAttribute("data-id"), target);
      return;
    }
    if (action === "result-status") {
      event.preventDefault();
      refreshResultStatus();
    }
  });

  window.addEventListener("popstate", function () {
    renderRoute(parseLocation());
  });

  function init() {
    var initial = parseLocation();
    history.replaceState({ cl: true, from: null }, "", location.href);
    if (initial.view === "overview") {
      loadOverview();
    } else {
      renderRoute(initial);
    }
  }

  init();
})();
