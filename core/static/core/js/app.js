/* Company Management System — small progressive enhancements, no libraries. */
(function () {
  "use strict";
  /* Texts written by this file, in the page's language (see core/js_texts.py). */
  var TEXTS = (function () { try { return JSON.parse(document.getElementById("js-texts").textContent); } catch (e) { return {}; } })();
  function T(text, vars) {
    var out = TEXTS[text] || text;
    if (vars) Object.keys(vars).forEach(function (k) { out = out.split("{" + k + "}").join(vars[k]); });
    return out;
  }

  var root = document.documentElement;
  var $ = function (sel, ctx) { return (ctx || document).querySelector(sel); };
  var $$ = function (sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); };
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  };
  var desktop = window.matchMedia("(min-width: 1024px)");

  /* ---------------- Theme ---------------- */
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-theme-toggle]")) return;
    var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    store.set("cms-theme", next);
  });

  /* ---------------- Sidebar ---------------- */
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-sidebar-toggle]")) {
      if (desktop.matches) {
        var collapsed = root.classList.toggle("sidebar-collapsed");
        store.set("cms-sidebar", collapsed ? "collapsed" : "open");
      } else {
        root.classList.toggle("sidebar-open");
      }
    } else if (e.target.closest("[data-sidebar-close]")) {
      root.classList.remove("sidebar-open");
    }
    var sub = e.target.closest("[data-submenu-toggle]");
    if (sub) {
      var open = sub.getAttribute("aria-expanded") !== "true";
      // Accordion: opening one section closes the others.
      $$("[data-submenu-toggle]").forEach(function (head) {
        var expand = head === sub ? open : false;
        head.setAttribute("aria-expanded", String(expand));
        var list = document.getElementById(head.getAttribute("aria-controls"));
        if (list) list.hidden = !expand;
      });
    }
  });

  /* ---------------- Dropdowns ---------------- */
  function menuOf(d) { return d._menu || $(".dropdown-menu", d); }
  function closeDropdowns(except) {
    $$("[data-dropdown]").forEach(function (d) {
      if (d === except) return;
      var btn = $("[data-dropdown-toggle]", d), menu = menuOf(d);
      if (btn) btn.setAttribute("aria-expanded", "false");
      if (menu) menu.hidden = true;
    });
    // Floating menus go back inside their own row (or are dropped, if the row was replaced).
    $$("body > .dropdown-menu.is-floating").forEach(function (menu) {
      if (menu._home && menu._home === except) return;
      menu.hidden = true;
      menu.classList.remove("is-floating");
      if (menu._home && document.body.contains(menu._home)) { menu._home.appendChild(menu); menu._home._menu = null; }
      else if (menu.parentNode) menu.parentNode.removeChild(menu);
    });
  }
  document.addEventListener("click", function (e) {
    var toggle = e.target.closest("[data-dropdown-toggle]");
    if (toggle) {
      var dd = toggle.closest("[data-dropdown]"), menu = menuOf(dd);
      var open = menu.hidden;
      closeDropdowns(dd);
      menu.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      if (open && dd.hasAttribute("data-dropdown-float")) floatMenu(dd, toggle, menu);
      return;
    }
    if (!e.target.closest(".dropdown-menu")) closeDropdowns();
  });
  // Menus inside scrolling tables float above the page so they are never cut off.
  function floatMenu(dd, toggle, menu) {
    // Moved to <body>: a scrolling or transformed table cannot clip it there.
    menu._home = dd;
    dd._menu = menu;
    document.body.appendChild(menu);
    menu.classList.add("is-floating");
    var r = toggle.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight, gap = 6;
    var left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8));
    var top = r.bottom + gap;
    if (top + h > window.innerHeight - 8 && r.top - gap - h > 8) top = r.top - gap - h;  // flip up near the bottom
    menu.style.left = left + "px";
    menu.style.top = top + "px";
  }
  window.addEventListener("scroll", function () {
    if ($(".dropdown-menu.is-floating:not([hidden])")) closeDropdowns();
  }, true);
  window.addEventListener("resize", function () {
    $$("body > .dropdown-menu.is-floating:not([hidden])").forEach(function (menu) {
      var toggle = menu._home && $("[data-dropdown-toggle]", menu._home);
      if (toggle) floatMenu(menu._home, toggle, menu);  // keep it beside its button
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { closeDropdowns(); root.classList.remove("sidebar-open"); }
    if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      var search = $(".search-box input");
      if (search) { e.preventDefault(); search.focus(); }
    }
  });

  /* ---------------- Toasts ---------------- */
  function dismiss(toast) {
    toast.classList.add("is-leaving");
    setTimeout(function () { toast.remove(); }, 260);
  }
  $$(".toast").forEach(function (t, i) {
    if (!t.classList.contains("toast-error")) setTimeout(function () { dismiss(t); }, 5000 + i * 600);
  });
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-toast-close]");
    if (btn) dismiss(btn.closest(".toast"));
  });

  /* ---------------- Salary editor: other deductions and live take-home ---------------- */
  $$("[data-salary]").forEach(function (box) {
    var form = box.closest("form");
    var rates = JSON.parse(document.getElementById("payroll-rates").textContent);
    var rowsBox = $("[data-ded-rows]", box);
    var template = $("[data-ded-template]", box);
    var total = form.querySelector("input[name$='-TOTAL_FORMS']");
    var gross = $("[data-gross]", box);
    var currency = box.dataset.currency || "";
    var TONES = { NSSF: "indigo", PAYE: "rose", HESLB: "amber", NHIF: "teal" };
    var OTHER = ["violet", "blue", "orange", "slate"];

    function num(v) { var n = parseFloat(String(v || "").replace(/,/g, "")); return isFinite(n) && n > 0 ? n : 0; }
    function round(n) { return Math.round(n * 100) / 100; }
    function fmt(n) {
      return (n < 0 ? "−" : "") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
    }
    function paye(taxable) {
      var tax = 0, lower = 0;
      for (var i = 0; i < rates.bands.length; i++) {
        var upper = rates.bands[i][0], rate = rates.bands[i][1];
        if (taxable <= lower) break;
        var top = upper === null ? taxable : Math.min(taxable, upper);
        tax += (top - lower) * rate / 100;
        if (upper === null) break;
        lower = upper;
      }
      return round(tax);
    }
    function on(name) { var el = form.elements[name]; return el && el.checked; }
    function liveRows() { return $$("[data-ded-row]", rowsBox).filter(function (r) { return !r.hidden; }); }
    function field(row, suffix) { return row.querySelector("[name$='-" + suffix + "']"); }

    function calc() {
      var g = num(gross && gross.value);
      var lines = [];
      var nssf = on("deduct_nssf") ? round(g * rates.nssf / 100) : 0;
      var nhif = on("deduct_nhif") ? round(g * rates.nhif / 100) : 0;
      if (on("deduct_nssf")) lines.push(["NSSF", nssf]);
      if (on("deduct_paye")) lines.push(["PAYE", paye(Math.max(g - nssf - nhif, 0))]);  // taxable: gross less NSSF and NHIF
      if (on("deduct_heslb")) lines.push(["HESLB", round(g * rates.heslb / 100)]);
      if (on("deduct_nhif")) lines.push(["NHIF", nhif]);
      liveRows().forEach(function (row, i) {
        var kind = field(row, "kind").value, value = num(field(row, "value").value);
        var amount = round(kind === "percent" ? g * value / 100 : value);
        $("[data-ded-suffix]", row).textContent = kind === "percent" ? "%" : currency;
        $("[data-ded-amount]", row).textContent = value ? fmt(amount) : "—";
        lines.push([field(row, "name").value.trim() || T("Other deduction"), amount, OTHER[i % OTHER.length]]);
      });
      var sum = round(lines.reduce(function (s, l) { return s + l[1]; }, 0));
      var net = round(g - sum);

      $("[data-gross-out]", box).textContent = g ? fmt(g) : "—";
      $("[data-net]", box).textContent = g ? fmt(net) : "—";
      $("[data-net]", box).classList.toggle("is-negative", net < 0);
      $("[data-total]", box).textContent = sum ? "−" + fmt(sum) : "0";
      $("[data-negative]", box).hidden = !(net < 0);
      var list = $("[data-lines]", box);
      list.innerHTML = "";
      var bar = $("[data-bar]", box);
      bar.innerHTML = "";
      lines.forEach(function (l) {
        var tone = l[2] || TONES[l[0]] || "slate";
        var li = document.createElement("li");
        li.className = "tone-" + tone;
        li.innerHTML = "<span><i></i></span><strong></strong>";
        li.firstChild.appendChild(document.createTextNode(l[0]));
        li.lastChild.textContent = "−" + fmt(l[1]);
        list.appendChild(li);
        if (g && l[1]) {
          var seg = document.createElement("span");
          seg.className = "tone-" + tone;
          seg.style.width = Math.min(100, l[1] / g * 100) + "%";
          bar.appendChild(seg);
        }
      });
      if (g && net > 0) {
        var seg = document.createElement("span");
        seg.className = "is-net";
        seg.style.width = net / g * 100 + "%";
        bar.appendChild(seg);
      }
      $("[data-ded-empty]", box).hidden = liveRows().length > 0;
    }

    $("[data-ded-add]", box).addEventListener("click", function () {
      var index = parseInt(total.value, 10);
      var holder = document.createElement("div");
      holder.innerHTML = template.innerHTML.replace(/__prefix__/g, index);
      var row = holder.firstElementChild;
      rowsBox.appendChild(row);
      total.value = index + 1;
      field(row, "name").focus();
      calc();
    });
    box.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-ded-remove]");
      if (!btn) return;
      var row = btn.closest("[data-ded-row]");
      field(row, "DELETE").checked = true;
      row.hidden = true;
      calc();
    });
    box.addEventListener("input", calc);
    box.addEventListener("change", calc);
    calc();
  });

  /* ---------------- Copy to clipboard ---------------- */
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy]");
    if (!btn || !navigator.clipboard) return;
    navigator.clipboard.writeText(btn.dataset.copy).then(function () {
      btn.classList.add("is-copied");
      setTimeout(function () { btn.classList.remove("is-copied"); }, 1400);
    });
  });

  /* ---------------- Password reveal ---------------- */
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-reveal]");
    if (!btn) return;
    var input = btn.parentNode.querySelector("input");
    var show = input.type === "password";
    input.type = show ? "text" : "password";
    btn.classList.toggle("is-shown", show);
    btn.setAttribute("aria-label", show ? T("Hide password") : T("Show password"));
  });

  /* ---------------- Loading state on submit ---------------- */
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.matches("[data-form]")) return;
    var btn = e.submitter || $("[type=submit]", form);
    if (btn && btn.dataset.loadingText) {
      setTimeout(function () {
        btn.classList.add("is-loading");
        var label = $("span", btn);
        if (label) label.textContent = btn.dataset.loadingText;
      }, 0);
    }
  });

  /* ---------------- Modals ---------------- */
  function openModal(dialog) {
    if (!dialog) return;
    if (typeof dialog.showModal === "function") { if (!dialog.open) dialog.showModal(); }
    else dialog.setAttribute("open", "");
    var first = $("input:not([type=hidden]):not([disabled]), select, textarea", dialog);
    if (first) setTimeout(function () { first.focus(); }, 30);
  }
  function closeModal(dialog) {
    if (!dialog) return;
    if (typeof dialog.close === "function") dialog.close(); else dialog.removeAttribute("open");
  }
  /* A popup opened on load covers the page's messages, so show them inside it too:
     "wrong code", "code expired", "code sent"... must be seen where the code is typed. */
  function messagesInto(dialog) {
    var toasts = $$(".toast");
    if (!toasts.length || dialog.querySelector("[data-modal-messages]")) return;
    var box = document.createElement("div");
    box.setAttribute("data-modal-messages", "");
    toasts.forEach(function (t) {
      var kind = t.classList.contains("toast-error") ? "error" : t.classList.contains("toast-warning") ? "warning"
        : t.classList.contains("toast-success") ? "success" : "info";
      var alert = document.createElement("div");
      alert.className = "alert alert-" + kind;
      alert.setAttribute("role", kind === "error" ? "alert" : "status");
      alert.textContent = ($("span", t) || t).textContent.trim();
      box.appendChild(alert);
    });
    var body = $(".modal-body", dialog) || dialog.firstElementChild;
    body.insertBefore(box, body.firstChild);
  }
  $$("[data-modal][data-open-on-load]").forEach(function (d) { messagesInto(d); openModal(d); });
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-open-modal]");
    if (opener) {
      e.preventDefault(); closeDropdowns();
      var target = document.getElementById(opener.dataset.openModal);
      if (target && opener.dataset.moveUrl) {  // one "move file" popup serves every row
        $("[data-move-form]", target).action = opener.dataset.moveUrl;
        var label = $("[data-move-label]", target);
        if (label) label.textContent = opener.dataset.moveName || "";
      }
      openModal(target); return;
    }
    var closer = e.target.closest("[data-modal-close]");
    if (closer) { closeModal(closer.closest("dialog")); return; }
    if (e.target.matches("dialog[data-modal]")) closeModal(e.target);  // click on the backdrop
  });

  /* Confirm popup: [data-confirm data-url data-title data-message] */
  document.addEventListener("click", function (e) {
    var trigger = e.target.closest("[data-confirm]");
    if (!trigger) return;
    e.preventDefault();
    closeDropdowns();
    var dialog = $("#confirm-dialog");
    if (!dialog) return;
    $("[data-confirm-form]", dialog).action = trigger.dataset.url;
    $("[data-confirm-title]", dialog).textContent = trigger.dataset.title || T("Are you sure?");
    $("[data-confirm-message]", dialog).textContent = trigger.dataset.message || "";
    var submit = $("[data-confirm-submit]", dialog);
    submit.textContent = trigger.dataset.action || T("Delete");
    // Type-to-confirm: the button stays off until the phrase is typed (data-confirm-text, default DELETE).
    var phrase = trigger.dataset.confirmText || "DELETE";
    $("[data-confirm-phrase]", dialog).textContent = phrase;
    var input = $("[data-confirm-input]", dialog);
    input.value = "";
    input.placeholder = phrase;
    dialog.dataset.phrase = phrase;
    submit.disabled = true;
    openModal(dialog);
  });
  var typed = function (dialog) {
    var input = $("[data-confirm-input]", dialog);
    return input.value.trim().toUpperCase() === (dialog.dataset.phrase || "DELETE").toUpperCase();
  };
  document.addEventListener("input", function (e) {
    if (!e.target.matches("[data-confirm-input]")) return;
    var dialog = e.target.closest("dialog");
    $("[data-confirm-submit]", dialog).disabled = !typed(dialog);
  });
  document.addEventListener("submit", function (e) {
    if (e.target.matches("[data-confirm-form]") && !typed(e.target.closest("dialog"))) e.preventDefault();
  }, true);

  /* Remote popup: a[data-remote-modal] loads its form into #remote-dialog */
  document.addEventListener("click", function (e) {
    var link = e.target.closest("a[data-remote-modal]");
    var dialog = $("[data-remote-dialog]");
    if (!link || !dialog || !window.fetch) return;
    e.preventDefault();
    dialog.innerHTML = '<div class="modal-loading"><span class="spinner"></span></div>';
    openModal(dialog);
    fetch(link.href, { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw r; return r.text(); })
      .then(function (html) { dialog.innerHTML = html; openModal(dialog); })
      .catch(function () { window.location.href = link.href; });
  });

  /* ---------------- Live employee filters ---------------- */
  $$("form[data-live-filter]").forEach(function (form) {
    var target = $(form.dataset.target);
    var exportLinks = $$("[data-export-link]");
    var badge = $("[data-filter-count]", form);
    var timer, controller;

    function query(extra) {
      var params = new URLSearchParams(new FormData(form));
      Array.from(params.keys()).forEach(function (k) { if (!params.get(k)) params.delete(k); });
      if (params.get("sort") === "name") params.delete("sort");
      if (extra) Object.keys(extra).forEach(function (k) { params.set(k, extra[k]); });
      return params;
    }
    function countFilters() {
      var n = 0;
      ["contract", "department", "type", "gender", "role"].forEach(function (k) { if (form.elements[k] && form.elements[k].value) n++; });
      if ((form.elements.joined_from && form.elements.joined_from.value) || (form.elements.joined_to && form.elements.joined_to.value)) n++;
      if (form.querySelector("[name=status]:checked") && form.querySelector("[name=status]:checked").value) n++;
      badge.textContent = n; badge.hidden = n === 0;
    }
    function load(params, scroll) {
      if (!window.fetch || !target) { form.submit(); return; }
      if (controller) controller.abort();
      controller = window.AbortController ? new AbortController() : null;
      form.classList.add("is-loading");
      var qs = params.toString();
      var url = window.location.pathname + (qs ? "?" + qs : "");
      var partial = new URLSearchParams(params); partial.set("partial", "1");
      fetch(window.location.pathname + "?" + partial.toString(), {
        headers: { "X-Requested-With": "fetch" }, credentials: "same-origin",
        signal: controller ? controller.signal : undefined
      })
        .then(function (r) { if (!r.ok) throw r; return r.text(); })
        .then(function (html) {
          target.innerHTML = html;
          history.replaceState(null, "", url);
          exportLinks.forEach(function (a) {
            var link = new URLSearchParams(qs);
            if (a.hasAttribute("data-pdf")) link.set("pdf", "1"); else link.delete("pdf");
            var tail = link.toString();
            a.href = a.getAttribute("href").split("?")[0] + (tail ? "?" + tail : "");
          });
          var bulkNext = $("[data-bulk-form] [name=next]");
          if (bulkNext) bulkNext.value = url;
          if (scroll) target.closest(".card").scrollIntoView({ behavior: "smooth", block: "start" });
        })
        .catch(function (err) { if (!err || err.name !== "AbortError") window.location.href = url; })
        .then(function () { form.classList.remove("is-loading"); });
    }

    form.addEventListener("input", function (e) {
      if (e.target.name !== "q") return;
      clearTimeout(timer);
      timer = setTimeout(function () { load(query()); }, 280);
    });
    form.addEventListener("change", function (e) {
      if (e.target.name === "q") return;
      countFilters();
      load(query());
    });
    form.addEventListener("submit", function (e) { e.preventDefault(); load(query()); });

    var toggle = $("[data-filter-toggle]", form);
    if (toggle) toggle.addEventListener("click", function () {
      var panel = document.getElementById(toggle.getAttribute("aria-controls"));
      panel.hidden = !panel.hidden;
      toggle.setAttribute("aria-expanded", String(!panel.hidden));
    });

    // Pagination inside the results loads in place.
    if (target) target.addEventListener("click", function (e) {
      var a = e.target.closest("a.pager-btn");
      if (!a) return;
      e.preventDefault();
      load(new URLSearchParams(a.getAttribute("href").replace(/^\?/, "")), true);
    });
  });

  /* ---------------- Bulk selection ---------------- */
  function syncBulk() {
    var items = $$("[data-bulk-item]");
    var chosen = items.filter(function (i) { return i.checked; });
    var bar = $("[data-bulk-bar]");
    items.forEach(function (i) { i.closest("tr").classList.toggle("is-selected", i.checked); });
    if (bar) { bar.hidden = chosen.length === 0; $("[data-bulk-count]", bar).textContent = chosen.length; }
    var all = $("[data-bulk-all]");
    if (all) {
      all.checked = items.length > 0 && chosen.length === items.length;
      all.indeterminate = chosen.length > 0 && chosen.length < items.length;
    }
  }
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-bulk-all]")) {
      $$("[data-bulk-item]").forEach(function (i) { i.checked = e.target.checked; });
      syncBulk();
    } else if (e.target.matches("[data-bulk-item]")) {
      syncBulk();
    }
  });
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-bulk-clear]")) return;
    $$("[data-bulk-item], [data-bulk-all]").forEach(function (i) { i.checked = false; });
    syncBulk();
  });

  /* ---------------- Permission picker (role form) ---------------- */
  $$("[data-picker]").forEach(function (picker) {
    function boxes(ctx) { return $$("input[name=permissions]:not(:disabled)", ctx); }
    function sync() {
      $("[data-picker-count]", picker).textContent = $$("input[name=permissions]:checked", picker).length;
      $$("[data-picker-group]", picker).forEach(function (g) {
        var b = boxes(g), on = b.filter(function (x) { return x.checked; }).length;
        var all = $("[data-picker-all]", g);
        all.checked = b.length > 0 && on === b.length;
        all.indeterminate = on > 0 && on < b.length;
        all.disabled = b.length === 0;
      });
    }
    picker.addEventListener("change", function (e) {
      if (e.target.matches("[data-picker-all]")) {
        boxes(e.target.closest("[data-picker-group]")).forEach(function (x) { x.checked = e.target.checked; });
      }
      sync();
    });
    picker.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-picker-set]");
      if (!btn) return;
      boxes(picker).forEach(function (x) { x.checked = btn.dataset.pickerSet === "all"; });
      sync();
    });
    sync();
  });

  /* ---------------- Photo / logo preview ---------------- */
  document.addEventListener("change", function (e) {
    if (!e.target.matches("input[type=file][name=photo], input[type=file][name=logo]") || !e.target.files.length) return;
    if (!window.URL) return;
    var src = URL.createObjectURL(e.target.files[0]);
    $$("[data-photo-preview], [data-logo-preview]").forEach(function (box) {
      box.innerHTML = "";
      box.classList.add("has-logo");
      var img = document.createElement("img");
      img.alt = ""; img.src = src;
      box.appendChild(img);
    });
  });

  /* Live text preview: [data-preview="<input id>"] mirrors that input */
  $$("[data-preview]").forEach(function (out) {
    var input = document.getElementById(out.dataset.preview);
    if (!input) return;
    input.addEventListener("input", function () {
      out.textContent = input.value.trim() || out.dataset.empty || "";
    });
  });

  /* ---------------- Instant card filter (departments) ---------------- */
  $$("[data-instant-filter]").forEach(function (input) {
    var cards = $$(input.dataset.instantFilter);
    var empty = $("[data-instant-empty]");
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase(), shown = 0;
      cards.forEach(function (c) {
        var hit = !q || c.dataset.text.indexOf(q) !== -1;
        c.hidden = !hit; if (hit) shown++;
      });
      if (empty) empty.hidden = shown > 0;
    });
  });

  /* ---------------- Payroll: search rows, remove employees, live totals ---------------- */
  $$("[data-pay-search]").forEach(function (input) {
    var rows = $$("[data-pay-row]");
    var empty = $("[data-pay-empty]");
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase(), shown = 0;
      rows.forEach(function (r) { var hit = !q || r.dataset.text.indexOf(q) !== -1; r.hidden = !hit; if (hit) shown++; });
      if (empty) empty.hidden = shown > 0;
    });
  });

  var review = $("[data-payroll-review]");
  if (review) {
    var payRows = $$("[data-pay-row]", review);
    var FIELDS = ["gross", "nssf", "paye", "heslb", "nhif", "other_total", "total_deductions", "net",
                  "employer_nssf", "employer_nhif", "sdl", "wcf", "employer_total"];
    var cents = function (v) { return Math.round(parseFloat(v || "0") * 100); };
    var fmt = function (c) {  // cents -> "1,250,000" or "1,250.50", like the money filter
      var neg = c < 0; c = Math.abs(c);
      var whole = Math.floor(c / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
      var frac = c % 100;
      return (neg ? "-" : "") + whole + (frac ? "." + (frac < 10 ? "0" : "") + frac : "");
    };
    var allBox = $("[data-pay-all]", review);
    var restore = $("[data-pay-restore]", review);

    var recalc = function () {
      var sums = {}, others = {}, count = 0, excluded = 0, selectable = 0;
      FIELDS.forEach(function (f) { sums[f] = 0; });
      payRows.forEach(function (row) {
        var box = $("[data-pay-include]", row);
        if (!box || box.disabled) return;
        selectable++;
        row.classList.toggle("is-excluded", !box.checked);
        if (!box.checked) { excluded++; return; }
        count++;
        FIELDS.forEach(function (f) { sums[f] += cents(row.getAttribute("data-v-" + f)); });
        var map = JSON.parse(row.dataset.others || "{}");
        Object.keys(map).forEach(function (k) { others[k] = (others[k] || 0) + cents(map[k]); });
      });
      sums.cost = sums.gross + sums.employer_total;
      $$("[data-sum]", review).forEach(function (el) {
        var key = el.dataset.sum;
        el.textContent = key === "count" ? count : fmt(sums[key] || 0);
      });
      $$("[data-expense]", review).forEach(function (li) {
        var key = li.dataset.expense;
        var value = key.indexOf("other:") === 0 ? (others[key] || 0) : (sums[key] || 0);
        $("[data-expense-amount]", li).textContent = fmt(value);
        li.hidden = value === 0;
      });
      if (allBox) { allBox.checked = excluded === 0; allBox.indeterminate = excluded > 0 && count > 0; }
      if (restore) restore.hidden = excluded === 0;
      $$("[data-pay-submit]").forEach(function (b) { b.disabled = count === 0; });
    };

    review.addEventListener("change", function (e) {
      if (e.target.matches("[data-pay-all]")) {
        $$("[data-pay-include]:not(:disabled)", review).forEach(function (b) { b.checked = e.target.checked; });
      }
      if (e.target.matches("[data-pay-all], [data-pay-include]")) recalc();
    });
    review.addEventListener("click", function (e) {
      if (e.target.closest("[data-pay-restore]")) {
        $$("[data-pay-include]:not(:disabled)", review).forEach(function (b) { b.checked = true; });
        recalc();
      }
    });
    recalc();
  }

  /* Filters that apply as soon as a value changes */
  $$("form[data-auto-submit]").forEach(function (form) {
    form.addEventListener("change", function () { form.submit(); });
  });

  /* ---------------- Payment request: action tabs ---------------- */
  $$("[data-act-tabs]").forEach(function (box) {
    var tabs = $$("[data-act-tab]", box), panels = $$("[data-act-panel]", box);
    var show = function (name) {
      tabs.forEach(function (t) { t.setAttribute("aria-selected", t.dataset.actTab === name ? "true" : "false"); });
      panels.forEach(function (p) { p.hidden = p.dataset.actPanel !== name; });
    };
    var start = tabs.filter(function (t) { return t.getAttribute("aria-selected") === "true"; })[0] || tabs[0];
    if (start) show(start.dataset.actTab);
    tabs.forEach(function (t) { t.addEventListener("click", function () { show(t.dataset.actTab); }); });
  });

  /* ---------------- Person picker: type a name, choose from the matches ---------------- */
  $$("[data-person-picker]").forEach(function (box) {
    var input = $("[data-picker-input]", box), hidden = $("[data-picker-value]", box);
    var list = $(".picker-list", box), empty = $(".picker-empty", box), clear = $("[data-picker-clear]", box);
    var options = $$(".picker-option", box), shown = [], active = -1, LIMIT = 8;
    var role = $("[data-picker-role]", box);
    var showRole = function (o) {
      var small = o && $(".picker-text small", o);
      if (!role) return;
      role.textContent = small ? small.textContent : "";
      role.hidden = !small;
      role.classList.toggle("is-ag", !!small && small.textContent.indexOf("Ag.") === 0);
    };

    var setActive = function (i) {
      shown.forEach(function (o, k) { o.classList.toggle("is-active", k === i); o.setAttribute("aria-selected", k === i ? "true" : "false"); });
      active = i;
      if (shown[i]) shown[i].scrollIntoView({ block: "nearest" });
    };
    var open = function () {
      var words = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      var chosen = hidden.value && options.filter(function (o) { return o.dataset.value === hidden.value; })[0];
      if (chosen && input.value === chosen.dataset.name) words = [];  // show everyone again after a choice
      shown = [];
      options.forEach(function (o) {
        var hit = words.every(function (w) { return o.dataset.text.indexOf(w) !== -1; }) && shown.length < LIMIT;
        o.hidden = !hit;
        if (hit) shown.push(o);
      });
      empty.hidden = shown.length > 0;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      setActive(shown.length ? 0 : -1);
    };
    var close = function () { list.hidden = true; input.setAttribute("aria-expanded", "false"); };
    var choose = function (o) {
      hidden.value = o.dataset.value;
      input.value = o.dataset.name;
      clear.hidden = false;
      showRole(o);
      box.classList.add("has-value");
      var field = box.closest(".field");
      if (field) field.classList.remove("has-error");
      close();
    };
    if (hidden.value) box.classList.add("has-value");

    input.addEventListener("focus", open);
    input.addEventListener("input", function () {
      hidden.value = ""; box.classList.remove("has-value"); showRole(null); clear.hidden = !input.value; open();
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.hidden) return open();
        if (!shown.length) return;
        setActive((active + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length);
      } else if (e.key === "Enter") {
        if (!list.hidden && shown[active]) { e.preventDefault(); choose(shown[active]); }
      } else if (e.key === "Escape") {
        if (!list.hidden) { e.preventDefault(); e.stopPropagation(); close(); }
      }
    });
    input.addEventListener("blur", function () {
      setTimeout(close, 120);
      // Typed a full name exactly? Take it; otherwise an unfinished search is cleared.
      if (!hidden.value && input.value.trim()) {
        var exact = options.filter(function (o) { return o.dataset.name.toLowerCase() === input.value.trim().toLowerCase(); });
        if (exact.length === 1) choose(exact[0]);
      }
    });
    list.addEventListener("mousedown", function (e) {
      var o = e.target.closest(".picker-option");
      e.preventDefault();
      if (o) choose(o);
    });
    clear.addEventListener("click", function () {
      hidden.value = ""; input.value = ""; clear.hidden = true; box.classList.remove("has-value"); input.focus();
    });
  });

  /* ---------------- Money inputs: 1250000 -> 1,250,000 while typing ---------------- */
  var formatMoney = function (raw) {
    var clean = raw.replace(/[^\d.]/g, "");
    var dot = clean.indexOf(".");
    var whole = dot === -1 ? clean : clean.slice(0, dot);
    var frac = dot === -1 ? null : clean.slice(dot + 1).replace(/\./g, "").slice(0, 2);
    whole = whole.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return frac === null ? whole : (whole || "0") + "." + frac;
  };
  $$("input[data-money]").forEach(function (input) { if (input.value) input.value = formatMoney(input.value); });
  // Delegated, in the capture phase: works for rows added later (e.g. deductions)
  // and runs before other listeners (such as the take-home preview) read the value.
  document.addEventListener("input", function (e) {
    var input = e.target;
    if (!input.matches || !input.matches("input[data-money]")) return;
    // Keep the caret after the same number of digits once commas move.
    var caret = input.selectionStart || 0;
    var before = input.value.slice(0, caret).replace(/[^\d.]/g, "").length;
    var next = formatMoney(input.value);
    if (next === input.value) return;
    input.value = next;
    var pos = 0, seen = 0;
    while (pos < next.length && seen < before) { if (/[\d.]/.test(next[pos])) seen++; pos++; }
    input.setSelectionRange(pos, pos);
  }, true);

  /* ---------------- File picker: show the chosen file name ---------------- */
  $$("[data-file-drop]").forEach(function (drop) {
    var input = $("input[type=file]", drop), label = $("[data-file-name]", drop);
    if (!input || !label) return;
    var empty = label.textContent;
    input.addEventListener("change", function () {
      var f = input.files && input.files[0];
      label.textContent = f ? f.name : empty;
      drop.classList.toggle("has-file", !!f);
    });
  });

  /* ---------------- Form section nav (employee form) ---------------- */
  var navLinks = $$(".form-nav a");
  if (navLinks.length && "IntersectionObserver" in window) {
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        navLinks.forEach(function (a) { a.classList.toggle("is-current", a.getAttribute("href") === "#" + entry.target.id); });
      });
    }, { rootMargin: "-30% 0px -60% 0px" });
    navLinks.forEach(function (a) { var s = $(a.getAttribute("href")); if (s) observer.observe(s); });
  }
  // Jump to the first field with an error.
  var firstError = $(".form .has-error");
  if (firstError && !firstError.closest("dialog")) firstError.scrollIntoView({ block: "center" });

  /* ---------------- Documents: access checklists (filter, counts) ---------------- */
  $$("[data-checklist]").forEach(function (list) {
    var count = $("[data-checklist-count]", list);
    var search = $("[data-checklist-search]", list);
    var empty = $("[data-checklist-empty]", list);
    var items = $$("[data-text]", list);
    function sync() {
      var n = $$("input[type=checkbox]:checked", list).length;
      count.textContent = n;
      count.classList.toggle("is-on", n > 0);
      list.classList.toggle("has-picks", n > 0);
      var sum = $('[data-access-sum="' + list.dataset.checklist + '"]');
      if (sum) { sum.textContent = n; sum.classList.toggle("is-on", n > 0); }
    }
    list.addEventListener("change", sync);
    if (search) search.addEventListener("input", function () {
      var q = search.value.trim().toLowerCase(), shown = 0;
      items.forEach(function (i) { var hit = !q || i.dataset.text.indexOf(q) !== -1; i.hidden = !hit; if (hit) shown++; });
      if (empty) empty.hidden = shown > 0;
    });
    sync();
  });

  /* Documents: a confidential document can never be open to everyone */
  $$("[data-level-form]").forEach(function (form) {
    function sync() {
      var level = form.querySelector("input[name=confidentiality]:checked");
      var secret = !!level && level.value === "confidential";
      var all = form.querySelector("input[name=open_to_all]");
      if (all) {
        if (secret) all.checked = false;
        all.disabled = secret;
        all.closest(".field").classList.toggle("is-disabled", secret);
      }
      form.classList.toggle("is-confidential", secret);
      var everyone = $("[data-sum-all-text]", form);
      if (everyone) { var on = !!all && all.checked; everyone.textContent = on ? T("Yes") : T("No"); everyone.classList.toggle("is-on", on); }
    }
    form.addEventListener("change", sync);
    sync();
  });

  /* Documents: confidential viewer – no right-click, dragging, copying or printing */
  $$("[data-protected]").forEach(function (box) {
    ["contextmenu", "dragstart", "copy", "selectstart"].forEach(function (type) {
      box.addEventListener(type, function (e) { e.preventDefault(); });
    });
    document.addEventListener("keydown", function (e) {
      var k = (e.key || "").toLowerCase();
      if ((e.ctrlKey || e.metaKey) && (k === "s" || k === "p" || k === "c")) e.preventDefault();
    });
    document.body.classList.add("no-print");
  });

  /* Charts: hover/focus tooltip for any [data-tip] (title in data-tip-title) */
  var tip = null;
  function tipFor(el) { return el && el.closest ? el.closest("[data-tip]") : null; }
  function showTip(el, x, y) {
    if (!tip) { tip = document.createElement("div"); tip.className = "chart-tip"; tip.setAttribute("role", "tooltip"); document.body.appendChild(tip); }
    tip.textContent = "";
    var title = el.getAttribute("data-tip-title");
    if (title) { var strong = document.createElement("strong"); strong.textContent = title; tip.appendChild(strong); }
    tip.appendChild(document.createTextNode(el.getAttribute("data-tip")));
    if (x === undefined) { var r = el.getBoundingClientRect(); x = r.left + r.width / 2; y = r.top; }
    var half = tip.offsetWidth / 2 + 8;
    tip.style.left = Math.min(Math.max(x, half), window.innerWidth - half) + "px";
    tip.style.top = Math.max(y, tip.offsetHeight + 16) + "px";
    tip.classList.add("is-on");
  }
  function hideTip() { if (tip) tip.classList.toggle("is-on", false); }
  document.addEventListener("mousemove", function (e) {
    var el = tipFor(e.target);
    if (el) showTip(el, e.clientX, e.clientY - 4); else hideTip();
  });
  document.addEventListener("focusin", function (e) { var el = tipFor(e.target); if (el) showTip(el); });
  document.addEventListener("focusout", hideTip);
  window.addEventListener("scroll", hideTip, true);

  /* Charts: hovering a slice or its legend row highlights both and dims the rest */
  $$("[data-dim-scope]").forEach(function (scope) {
    function hot(key) {
      scope.classList.toggle("is-dimming", !!key);
      $$("[data-dim-key]", scope).forEach(function (el) {
        el.classList.toggle("is-hot", !!key && el.getAttribute("data-dim-key") === key);
      });
    }
    ["mouseover", "focusin"].forEach(function (type) {
      scope.addEventListener(type, function (e) {
        var el = e.target.closest("[data-dim-key]");
        hot(el ? el.getAttribute("data-dim-key") : null);
      });
    });
    scope.addEventListener("mouseleave", function () { hot(null); });
    scope.addEventListener("focusout", function () { hot(null); });
  });

  /* ---------------- Payment accounts: suggest banks or networks to match the method ---------------- */
  function syncPayMethod(select) {
    var row = select.closest("tr, form");
    if (!row) return;
    var lipa = select.value === "lipa", mobile = lipa || select.value === "mobile";
    var place = $("[data-pay-institution]", row), number = $("[data-pay-number]", row);
    if (place) { place.setAttribute("list", mobile ? "network-options" : "bank-options"); place.placeholder = mobile ? T("e.g. M-Pesa") : T("e.g. CRDB Bank"); }
    if (number) { number.placeholder = lipa ? "123456" : mobile ? "0712 345 678" : T("Account number"); number.inputMode = mobile ? "tel" : "text"; }
    var snippe = $("[data-via-snippe]", row);  // Snippe sends to bank accounts and mobile money only
    if (snippe) snippe.closest(".field").hidden = select.value !== "bank" && select.value !== "mobile";
  }
  $$("[data-pay-method]").forEach(syncPayMethod);
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-pay-method]")) syncPayMethod(e.target);
  });

  /* Paying a request: the employee's account comes from their profile, for the method chosen.
     A profile account replaces all three details together, so a name never stays beside someone else's
     number; otherwise only what came from the profile is cleared. All can then be edited. */
  $$("[data-pay-to]").forEach(function (payTo) {
    var form = payTo.closest("form"), who = JSON.parse(payTo.getAttribute("data-pay-to"));
    var method = $("[data-pay-method]", form);
    var boxes = { institution: $("[data-pay-institution]", form), account_name: $("[data-pay-name]", form), account_number: $("[data-pay-number]", form) };
    function profile(key) {
      if (payTo.value !== "employee") return "";
      var account = who.accounts[method.value];
      return account ? account[key] : key === "account_name" ? who.name : "";
    }
    function ours(key, value) {
      if (!value || (key === "account_name" && value === who.name)) return true;
      return Object.keys(who.accounts).some(function (m) { return who.accounts[m][key] === value; });
    }
    function fill() {
      var whole = payTo.value === "employee" && who.accounts[method.value];
      Object.keys(boxes).forEach(function (key) { if (whole || ours(key, boxes[key].value.trim())) boxes[key].value = profile(key); });
    }
    payTo.addEventListener("change", function () {
      if (payTo.value === "employee") {
        Object.keys(boxes).forEach(function (key) { boxes[key].value = ""; });
        var own = Object.keys(who.accounts);
        if (own.length && !who.accounts[method.value]) { method.value = own[0]; syncPayMethod(method); }
      }
      else if (who.supplier) {  // as written on the request
        method.value = who.supplier.method; syncPayMethod(method);
        Object.keys(boxes).forEach(function (key) { boxes[key].value = who.supplier[key]; });
        return;
      }
      fill();
    });
    method.addEventListener("change", fill);
  });
  /* Money being sent with Snippe: ask how it went, often at first, and show the page again once it is known. */
  $$("[data-payout-watch]").forEach(function (box) {
    var tries = 0;
    function ask() {
      tries += 1;
      fetch(box.getAttribute("data-payout-watch"), { credentials: "same-origin", headers: { "X-Requested-With": "fetch", "X-Background": "1" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.status !== "sending") return window.location.reload();
          if (!d) return;
          var progress = $("[data-payout-progress]", box);
          if (progress && d.progress) progress.textContent = d.progress;
          if (d.more) tries = Math.min(tries, 1);  // a payroll: this page keeps sending until the queue is empty
          next();
        })
        .catch(next);
    }
    function next() { if (tries < 40) setTimeout(ask, tries < 12 ? 6000 : 30000); }
    next();
  });
  /* A new request: the supplier's account is asked only when a supplier is to be paid. */
  $$("[data-request-pay-to]").forEach(function (select) {
    var box = $("[data-supplier]", select.closest("form"));
    function sync() { box.hidden = select.value !== "supplier"; }
    select.addEventListener("change", sync); sync();
  });

  /* ---------------- Assets: show the depreciation fields that apply; suggest the category's life ---------------- */
  function syncDepreciation(select) {
    $$("[data-dep-show]").forEach(function (box) {
      box.hidden = box.getAttribute("data-dep-show").split(" ").indexOf(select.value) === -1;
    });
  }
  var depSelect = $("[data-depreciation]");
  if (depSelect) {
    syncDepreciation(depSelect);
    depSelect.addEventListener("change", function () { syncDepreciation(depSelect); });
    var lives = $("#asset-lives") ? JSON.parse($("#asset-lives").textContent) : {};
    var cat = $("[data-asset-category]"), life = $("[name=useful_life_years]");
    if (cat && life) cat.addEventListener("change", function () {
      var years = lives[cat.value];
      if (years && !life.value) {
        life.value = years;
        if (depSelect.value === "none") { depSelect.value = "straight"; syncDepreciation(depSelect); }
      }
    });
  }

  /* ---------------- Leaves: count the days while choosing, and say what is left ---------------- */
  var leaveForm = $("[data-leave-form]");
  if (leaveForm && $("#leave-types")) {
    var leaveTypes = JSON.parse($("#leave-types").textContent);
    var holidays = $("#leave-holidays") ? JSON.parse($("#leave-holidays").textContent) : [];
    var hint = $("[data-leave-hint]", leaveForm);
    var typeSel = $("[name=leave_type]", leaveForm), startIn = $("[name=start]", leaveForm), endIn = $("[name=end]", leaveForm);
    var parse = function (v) { var p = (v || "").split("-"); return p.length === 3 ? new Date(+p[0], p[1] - 1, +p[2]) : null; };
    var iso = function (d) { return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); };
    var days = function (n) { return n === 1 ? T("1 day") : T("{n} days", { n: n }); };
    var showHint = function () {
      var t = leaveTypes[typeSel.value], a = parse(startIn.value), b = parse(endIn.value), parts = [], tone = "info";
      if (startIn.value && !endIn.value) endIn.min = startIn.value;
      if (!t) { hint.hidden = true; return; }
      if (a && b && b >= a) {
        var n = 0, skipped = 0;
        for (var d = new Date(a); d <= b; d.setDate(d.getDate() + 1)) {
          var off = t.count === "working" && (d.getDay() === 0 || d.getDay() === 6 || holidays.indexOf(iso(d)) !== -1);
          if (off) skipped++; else n++;
        }
        parts.push(T(t.count !== "working" ? "{days} (calendar days)" : skipped ? "{days} (working days, {skipped} weekend/holiday left out)" : "{days} (working days)", { days: "<b>" + days(n) + "</b>", skipped: skipped }));
        if (t.available !== null && n > t.available) {
          tone = "warning";
          parts.push(T("only {days} left — your approver may count the rest against another type", { days: days(t.available) }));
        } else if (t.available !== null) {
          parts.push(T("{days} left after this", { days: days(t.available - n) }));
        }
      } else if (a && b) {
        tone = "error"; parts.push(T("The last day is before the first day."));
      } else if (t.available !== null) {
        parts.push(T("{days} left", { days: days(t.available) }));
      } else {
        parts.push(T("No yearly limit"));
      }
      if (t.notice && !t.backdated) parts.push(T("apply {days} ahead", { days: days(t.notice) }));
      if (t.certificate) parts.push(T("a signed {doc} is needed — download the form after applying", { doc: t.certificate.toLowerCase() }));
      hint.className = "leave-hint alert alert-" + tone;
      hint.innerHTML = parts.join(" · ");
      hint.hidden = false;
    };
    [typeSel, startIn, endIn].forEach(function (el) { if (el) el.addEventListener("change", showHint); });
    if (startIn) startIn.addEventListener("change", function () { if (!endIn.value || endIn.value < startIn.value) endIn.value = startIn.value; showHint(); });
    showHint();
  }

  /* ---------------- Leave flow: show only the field the step kind needs ---------------- */
  var flowKind = $("[data-flow-kind]");
  if (flowKind) {
    var syncFlow = function () {
      $$("[data-flow-for]").forEach(function (box) { box.hidden = box.getAttribute("data-flow-for") !== flowKind.value; });
    };
    flowKind.addEventListener("change", syncFlow);
    syncFlow();
  }

  /* ---------------- Leave calendar: "+N more" opens the day ---------------- */
  document.addEventListener("click", function (e) {
    var more = e.target.closest("[data-cal-more]");
    if (!more) return;
    var day = more.closest(".cal-day");
    if (!more.dataset.label) more.dataset.label = more.textContent;
    day.classList.toggle("is-open");
    more.textContent = day.classList.contains("is-open") ? T("Show less") : more.dataset.label;
  });

  /* ---------------- Print buttons ---------------- */
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-print]")) window.print();
  });

  /* ---------------- Ledger: jump to another account ---------------- */
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-account-jump]")) location.href = e.target.value;
  });

  /* ---------------- Journal entries: live totals, add a line ---------------- */
  $$("form[data-journal], form[data-opening]").forEach(function (form) {
    var num = function (v) { var n = parseFloat(String(v || "").replace(/[,\s]/g, "")); return isNaN(n) ? 0 : n; };
    var fmt = function (n) { return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); };
    var isDr = function (el) { return /-debit$/.test(el.name) || /^dr_/.test(el.name); };
    var isCr = function (el) { return /-credit$/.test(el.name) || /^cr_/.test(el.name); };
    var drOut = $("[data-journal-dr]", form), crOut = $("[data-journal-cr]", form), diff = $("[data-journal-diff]", form);
    var opening = diff && diff.getAttribute("data-balancing") === "opening";
    var recalc = function () {
      var dr = 0, cr = 0;
      $$("input", form).forEach(function (el) { if (isDr(el)) dr += num(el.value); else if (isCr(el)) cr += num(el.value); });
      drOut.textContent = fmt(dr); crOut.textContent = fmt(cr);
      var gap = Math.round((dr - cr) * 100) / 100;
      diff.className = "journal-diff " + (gap === 0 && dr > 0 ? "is-ok" : dr || cr ? "is-off" : "");
      if (!dr && !cr) diff.textContent = opening ? T("Enter the balances.") : T("Enter the amounts: debits and credits must be equal.");
      else if (gap === 0) diff.textContent = T("Balanced: {amount} debited and credited.", { amount: fmt(dr) });
      else if (opening) diff.textContent = T(gap > 0 ? "{amount} will be credited to opening balance equity to balance it." : "{amount} will be debited to opening balance equity to balance it.", { amount: fmt(Math.abs(gap)) });
      else diff.textContent = T(gap > 0 ? "Not balanced: credits are short by {amount}." : "Not balanced: debits are short by {amount}.", { amount: fmt(Math.abs(gap)) });
    };
    form.addEventListener("input", recalc);
    var add = $("[data-journal-add]", form), rows = $("[data-journal-rows]", form);
    if (add && rows) add.addEventListener("click", function () {
      var total = $("[name$=TOTAL_FORMS]", form), n = parseInt(total.value, 10);
      var row = rows.lastElementChild.cloneNode(true);
      $$("input, select", row).forEach(function (el) {
        el.name = el.name.replace(/-\d+-/, "-" + n + "-");
        if (el.id) el.id = el.id.replace(/-\d+-/, "-" + n + "-");
        if (el.tagName === "SELECT") el.selectedIndex = 0; else el.value = "";
      });
      $$(".error", row).forEach(function (e) { e.remove(); });
      rows.appendChild(row);
      total.value = n + 1;
    });
    recalc();
  });
  // ---- Unread chats on the top bar, asked for now and then (not counted as activity) ----
  (function () {
    var link = $("[data-chat-badge]");
    if (!link || !window.fetch) return;
    var badge = $(".bell-count", link);
    var menu = $$(".menu-head.is-link").filter(function (a) { return a.getAttribute("href") === link.getAttribute("href"); })[0];
    function show(n) {
      var text = n > 99 ? "99+" : String(n);
      badge.hidden = !n; badge.textContent = text;
      if (!menu) return;  // the same number beside "Chats" in the menu
      $$(".menu-badge", menu).forEach(function (e) { e.remove(); });
      if (!n) return;
      [["menu-badge rail-badge", $(".menu-icon", menu)], ["menu-badge", menu]].forEach(function (b) {
        var em = document.createElement("em");
        em.className = b[0]; em.textContent = text; b[1].appendChild(em);
      });
    }
    document.addEventListener("chat:unread", function (e) { show(e.detail); });
    if (document.querySelector("[data-chat]")) return;  // the chat page keeps it up to date itself
    function ask() {
      if (document.hidden) return;
      fetch(link.dataset.chatBadge, { credentials: "same-origin",
        headers: { "X-Requested-With": "fetch", "X-Background": "1" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d) show(d.unread); }).catch(function () {});
    }
    ask();
    setInterval(ask, 30000);
    document.addEventListener("visibilitychange", ask);
  })();

  // ---- Idle sign-out: warn a minute before IDLE_TIMEOUT_MINUTES runs out, then sign out ----
  // Activity in any open tab counts (shared through localStorage). While someone is busy on a
  // page without changing page, the server is pinged now and then so its own clock agrees.
  (function () {
    var dialog = document.getElementById("idle-dialog");
    if (!dialog) return;
    var limit = parseInt(dialog.dataset.idle, 10) * 1000;
    if (!limit) return;
    var KEY = "cms:last-activity", WARN = Math.min(60000, limit / 2), PING_EVERY = 60000;
    var form = $("[data-idle-signout]", dialog), left = $("[data-idle-left]", dialog);
    var token = $("input[name=csrfmiddlewaretoken]", form).value;
    var lastPing = Date.now(), busySincePing = false, done = false;

    function now() { return Date.now(); }
    function last() { var v = parseInt(localStorage.getItem(KEY), 10); return isNaN(v) ? now() : v; }
    function touch() {
      if (done) return;
      try { localStorage.setItem(KEY, String(now())); } catch (e) {}
      busySincePing = true;
    }
    function ping() {
      lastPing = now(); busySincePing = false;
      fetch(dialog.dataset.pingUrl, { method: "POST", credentials: "same-origin",
        headers: { "X-CSRFToken": token, "X-Requested-With": "fetch" } })
        .then(function (r) { if (r.status === 401) { done = true; window.location.reload(); } })
        .catch(function () {});
    }
    function signOut() {
      if (done) return;
      done = true;
      try { localStorage.removeItem(KEY); } catch (e) {}
      form.submit();
    }
    var lastMove = 0;
    function onActivity(e) {
      if (dialog.open) return;                 // only the dialog's buttons count once it shows
      if (e.type === "mousemove") { var t = now(); if (t - lastMove < 5000) return; lastMove = t; }
      touch();
    }
    ["mousemove", "mousedown", "keydown", "scroll", "touchstart", "wheel"].forEach(function (name) {
      window.addEventListener(name, onActivity, { passive: true, capture: true });
    });
    $("[data-idle-stay]", dialog).addEventListener("click", function () { touch(); ping(); closeModal(dialog); });
    dialog.addEventListener("cancel", function (e) { e.preventDefault(); touch(); ping(); closeModal(dialog); });
    window.addEventListener("storage", function (e) { if (e.key === KEY && dialog.open && e.newValue) closeModal(dialog); });

    touch(); busySincePing = false;
    setInterval(function () {
      if (done) return;
      var idle = now() - last(), remaining = limit - idle;
      if (remaining <= 0) { signOut(); return; }
      if (remaining <= WARN) {
        left.textContent = Math.ceil(remaining / 1000);
        if (!dialog.open) openModal(dialog);
      } else if (dialog.open) {
        closeModal(dialog);                    // another tab was used
      }
      if (busySincePing && now() - lastPing >= PING_EVERY) ping();
    }, 1000);
  })();
  // ---- New payment request: show what is left on the chosen budget item, and whether the amount fits ----
  Array.prototype.forEach.call(document.querySelectorAll("select[data-budget-select]"), function (select) {
    var form = select.closest("form");
    var hint = form.querySelector("[data-budget-hint]");
    var amount = form.querySelector("input[name=amount]");
    if (!hint) return;
    function num(v) { return parseFloat(String(v || "").replace(/,/g, "")) || 0; }
    function fmt(n) { return n.toLocaleString(undefined, { maximumFractionDigits: 2 }); }
    function update() {
      var opt = select.options[select.selectedIndex];
      if (!opt || !opt.dataset.total) { hint.hidden = true; return; }
      var total = num(opt.dataset.total), left = num(opt.dataset.available), used = num(opt.dataset.used);
      var want = amount ? num(amount.value) : 0;
      hint.hidden = false;
      hint.querySelector("[data-budget-left]").textContent = fmt(left);
      hint.querySelector("[data-budget-total]").textContent = fmt(total);
      hint.querySelector("[data-budget-bar]").style.width =
        (total > 0 ? Math.min(100, (used + want) / total * 100) : 100) + "%";
      var after = hint.querySelector("[data-budget-after]");
      if (want > left) {
        after.textContent = T(" · this amount is {amount} more than is left", { amount: fmt(want - left) });
        hint.classList.add("is-over");
      } else {
        after.textContent = want ? T(" · {amount} left after this request", { amount: fmt(left - want) }) : "";
        hint.classList.remove("is-over");
      }
    }
    // Only the budget items of the chosen department are offered.
    var dept = form.querySelector("select[data-budget-department]");
    var none = form.querySelector("[data-budget-none]");
    function filterByDepartment() {
      if (!dept) return;
      var chosen = dept.value, shown = 0;
      Array.prototype.forEach.call(select.options, function (opt) {
        if (!opt.value) return;  // "Choose the budget item…"
        var match = chosen && opt.dataset.department === chosen;
        opt.hidden = !match;
        if (!match) { opt.disabled = true; if (opt.selected) select.value = ""; }
        else { opt.disabled = num(opt.dataset.available) <= 0 && !opt.selected; shown++; }
      });
      if (none) none.hidden = !chosen || shown > 0;
      update();
    }
    if (dept) dept.addEventListener("change", filterByDepartment);
    select.addEventListener("change", update);
    if (amount) amount.addEventListener("input", update);
    filterByDepartment();
    update();
  });
})();
