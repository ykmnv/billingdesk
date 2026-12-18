// BillingDesk progressive enhancements. Every feature also works without JS.
(function () {
  "use strict";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function announce(text) {
    var live = $("#live-status");
    if (!live) return;
    live.textContent = "";
    window.setTimeout(function () { live.textContent = text; }, 30);
  }

  // Navigation selects (client switcher, cutoff selector). A Go button is the no-JS fallback.
  $all("select[data-nav]").forEach(function (select) {
    var form = select.form;
    if (form) $all("[data-nav-fallback]", form).forEach(function (b) { b.hidden = true; });
    select.addEventListener("change", function () {
      var opt = select.options[select.selectedIndex];
      if (opt && opt.dataset.url) window.location.assign(opt.dataset.url);
      else if (form) form.submit();
    });
  });

  // Evidence panel: load the detail fragment beside the table instead of a full page load.
  var panel = $("#panel");
  var bench = $(".workbench");

  function markSelected(id) {
    $all("tr[data-finding]").forEach(function (tr) {
      var on = tr.dataset.finding === id;
      tr.classList.toggle("is-selected", on);
      var link = $("a.rowlink", tr);
      if (link) { if (on) link.setAttribute("aria-current", "true"); else link.removeAttribute("aria-current"); }
    });
  }

  function openPanel(url, id, push) {
    if (!panel) return false;
    panel.setAttribute("aria-busy", "true");
    panel.hidden = false;
    panel.innerHTML = '<div class="panel-body"><p class="muted" role="status">Loading evidence…</p></div>';
    if (bench) bench.classList.add("has-panel");
    document.body.classList.add("panel-open");
    var sep = url.indexOf("?") === -1 ? "?" : "&";
    return fetch(url + sep + "partial=1", { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (!r.ok) throw new Error(r.status === 403 ? "You don't have access to this item." : "Could not load this item (" + r.status + ").");
        return r.text();
      })
      .then(function (html) {
        panel.innerHTML = html;
        panel.removeAttribute("aria-busy");
        markSelected(id);
        if (push) window.history.pushState({ panel: url, id: id }, "", url);
        var h = $("h2", panel);
        if (h) { h.setAttribute("tabindex", "-1"); h.focus(); }
        wire(panel);
      })
      .catch(function (err) {
        panel.removeAttribute("aria-busy");
        panel.innerHTML = '<div class="panel-body"><div class="notice notice-error" role="alert"><p>' +
          (err.message || "Could not load this item.") + '</p><p><a href="' + url + '">Open it as a full page</a></p></div></div>';
      });
  }

  function closePanel(push) {
    if (!panel) return;
    panel.hidden = true;
    panel.innerHTML = "";
    if (bench) bench.classList.remove("has-panel");
    document.body.classList.remove("panel-open");
    var sel = $("tr.is-selected a.rowlink");
    markSelected(null);
    var listUrl = bench && bench.dataset.listUrl;
    if (push && listUrl) window.history.pushState({}, "", listUrl);
    if (sel) sel.focus();
  }

  function wire(root) {
    $all("[data-panel-close]", root).forEach(function (btn) {
      btn.addEventListener("click", function (e) { e.preventDefault(); closePanel(true); });
    });
    $all("[data-copy-target]", root).forEach(wireCopy);
    $all("[data-print]", root).forEach(function (b) { b.addEventListener("click", function () { window.print(); }); });
  }

  if (panel) {
    document.addEventListener("click", function (e) {
      var a = e.target.closest && e.target.closest("a[data-panel-link]");
      if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      e.preventDefault();
      openPanel(a.getAttribute("href"), a.dataset.panelLink, true);
    });
    window.addEventListener("popstate", function () { window.location.reload(); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !panel.hidden && bench && bench.dataset.listUrl) closePanel(true);
    });
    if (!panel.hidden) document.body.classList.add("panel-open");
  }

  // Arrow keys move between rows in the review table.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    var a = document.activeElement;
    if (!a || !a.classList || !a.classList.contains("rowlink")) return;
    var links = $all("a.rowlink");
    var i = links.indexOf(a);
    var next = links[i + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) { e.preventDefault(); next.focus(); }
  });

  // Copy to clipboard (email drafts). Never sends anything.
  function wireCopy(btn) {
    btn.addEventListener("click", function () {
      var target = document.getElementById(btn.dataset.copyTarget);
      if (!target) return;
      var text = target.value !== undefined ? target.value : target.textContent;
      var extra = btn.dataset.copyPrefix ? document.getElementById(btn.dataset.copyPrefix) : null;
      if (extra) text = "Subject: " + extra.value + "\n\n" + text;
      var done = function () { announce("Copied to clipboard. Nothing was sent."); btn.textContent = "Copied"; window.setTimeout(function () { btn.textContent = btn.dataset.label || "Copy email"; }, 2000); };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done, function () { fallback(target, done); });
      } else { fallback(target, done); }
    });
  }
  function fallback(target, done) {
    try { target.focus(); target.select(); document.execCommand("copy"); done(); }
    catch (err) { announce("Select the text and press Ctrl+C to copy."); }
  }

  // Select-all checkbox for export selections.
  $all("[data-select-all]").forEach(function (box) {
    box.addEventListener("change", function () {
      $all('input[type=checkbox][name="' + box.dataset.selectAll + '"]').forEach(function (c) { c.checked = box.checked; });
    });
  });

  // Confirm destructive submissions.
  $all("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) { if (!window.confirm(form.dataset.confirm)) e.preventDefault(); });
  });

  // Prevent double submission of import confirmations and other long posts.
  $all("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      window.setTimeout(function () { $all("button[type=submit]", form).forEach(function (b) { b.disabled = true; b.setAttribute("aria-disabled", "true"); }); }, 0);
      var s = $("[data-submitting]", form);
      if (s) { s.hidden = false; }
    });
  });

  wire(document);
})();
