/* The chat page: list, conversation, voice notes. No libraries. Text from people is only ever
   put on the page with textContent, never as HTML. */
(function () {
  "use strict";
  const app = document.querySelector("[data-chat]");
  if (!app) return;
  const DATA = JSON.parse(document.getElementById("chat-data").textContent);
  const LANG = document.documentElement.lang || "en", ROOT = app.dataset.root;
  const CSRF = app.querySelector("[name=csrfmiddlewaretoken]").value;
  const $ = (sel, ctx) => (ctx || app).querySelector(sel);
  const $$ = (sel, ctx) => Array.from((ctx || app).querySelectorAll(sel));
  const T = (text, vars) => {
    let out = DATA.texts[text] || text;
    Object.keys(vars || {}).forEach((k) => { out = out.split("{" + k + "}").join(vars[k]); });
    return out;
  };
  const CAN = DATA.can;  // what this person's roles allow; the server checks it too
  const people = new Map(DATA.people.map((p) => [p.id, p]));
  const list = $("[data-list]"), thread = $("[data-thread]"), room = $("[data-room]"), drawer = $("[data-people-drawer]");
  const box = $("[data-text]"), context = $("[data-context]"), infoPanel = $("[data-info-panel]");
  const REC_BARS = 40, NEAR = 120;

  /* ---------------- small helpers ---------------- */
  const PATHS = {
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', checks: '<path d="m2 12.5 4.5 4.5L15 8.5M11 16l1 1 10-9.5"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>',
    play: '<path d="M8 5.5v13l10.5-6.5z"/>', pause: '<path d="M8 5.5v13M16 5.5v13" stroke-width="4"/>',
    mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
    image: '<rect x="3.5" y="4.5" width="17" height="15" rx="3"/><circle cx="9" cy="10" r="1.6"/><path d="m5 18 5-5 3 3 2.5-2.5L20 17"/>',
    file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
    users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.5a6.5 6.5 0 0 1 3.5 5.5"/>',
    reply: '<path d="m9 7-5 5 5 5"/><path d="M4 12h9a7 7 0 0 1 7 7"/>', back: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    trash: '<path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 13h9l1-13"/>', search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>'
  };
  function icon(name) {
    const s = document.createElement("span");
    s.innerHTML = '<svg class="icon" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + PATHS[name] + "</svg>";
    return s.firstChild;
  }
  /* h("button.cls", {title: "…", onclick: fn}, child, "text", …) */
  function h(spec, attrs, ...kids) {
    const [tag, ...cls] = spec.split("."), el = document.createElement(tag);
    if (cls.length) el.className = cls.join(" ");
    if (tag === "button") el.type = "button";
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === false || v == null) return;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v);
    });
    el.append(...kids.filter((x) => x !== null && x !== undefined && x !== false && x !== ""));
    return el;
  }
  function label(name) { return { title: T(name), "aria-label": T(name) }; }
  function avatar(p, size) {
    const wrap = h("span.chat-av" + (size ? ".is-" + size : "")), a = h("span.avatar.tone-" + (p.tone || "slate"));
    if (p.group) a.append(icon("users"));
    else if (p.photo) a.append(h("img", { src: p.photo, alt: "" }));
    else a.append(p.initials || "?");
    wrap.append(a);
    return wrap;
  }
  const clockFmt = new Intl.DateTimeFormat(LANG, { hour: "2-digit", minute: "2-digit", hour12: false });
  const dayFmt = new Intl.DateTimeFormat(LANG, { weekday: "long", day: "numeric", month: "long" });
  const yearFmt = new Intl.DateTimeFormat(LANG, { day: "numeric", month: "long", year: "numeric" });
  const shortFmt = new Intl.DateTimeFormat(LANG, { day: "2-digit", month: "2-digit", year: "2-digit" });
  const clock = (ms) => clockFmt.format(ms);
  const dayKey = (ms) => new Date(ms).toDateString();
  function dayName(ms, short) {
    const now = new Date(), yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    if (dayKey(ms) === now.toDateString()) return short ? clock(ms) : T("Today");
    if (dayKey(ms) === yesterday.toDateString()) return T("Yesterday");
    if (short) return shortFmt.format(ms);
    return (new Date(ms).getFullYear() === now.getFullYear() ? dayFmt : yearFmt).format(ms);
  }
  const mmss = (s) => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
  const fileSize = (n) => (n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
  let toastTimer;
  function toast(text) {
    const el = $("[data-toast]");
    el.textContent = text; el.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, 5000);
  }
  function ask(title, text, yes) {
    const d = $("[data-ask]");
    $("[data-ask-title]").textContent = title; $("[data-ask-text]").textContent = text; $("[data-ask-yes]").textContent = yes;
    d.showModal();
    return new Promise((done) => {
      const end = (v) => { d.close(); done(v); };
      $("[data-ask-yes]").onclick = () => end(true); $("[data-ask-no]").onclick = () => end(false); d.oncancel = () => done(false);
    });
  }

  /* ---------------- talking to the server ---------------- */
  async function call(path, body, background) {
    const headers = { "X-Requested-With": "fetch" };
    if (background) headers["X-Background"] = "1";
    const options = { credentials: "same-origin", headers: headers };
    if (body) {
      headers["X-CSRFToken"] = CSRF; options.method = "POST";
      if (!(body instanceof FormData)) {
        const form = new FormData();
        Object.entries(body).forEach(([k, v]) => [].concat(v).forEach((x) => form.append(k, x)));
        body = form;
      }
      options.body = body;
    }
    const r = await fetch(ROOT + path, options);
    if (r.status === 401) { window.location.reload(); return new Promise(() => {}); }
    let data = null;
    try { data = await r.json(); } catch (e) { /* not JSON: an error page */ }
    if (!r.ok || !data) { const e = new Error((data && data.error) || T("Something went wrong. Please try again.")); e.status = r.status; throw e; }
    return data;
  }

  /* ---------------- the list ---------------- */
  let chats = DATA.chats, filter = "all", cur = null;
  const search = $("[data-search]");
  function drawList() {
    const q = search.value.trim().toLowerCase();
    const shown = chats.filter((c) => (!q || c.name.toLowerCase().includes(q)) &&
      (filter === "all" || (filter === "groups" ? c.group : c.unread > 0)));
    const top = list.scrollTop, had = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.chatId : null;
    list.replaceChildren(...shown.map((c) => {
      const last = h("span.chat-last");
      const typing = cur && cur.id === c.id && cur.state && cur.state.typing.length;
      if (typing) { last.classList.add("is-typing"); last.append(T("typing…")); } else {
        if (c.kind === "voice") last.append(icon("mic")); else if (c.kind === "image") last.append(icon("image")); else if (c.kind === "file") last.append(icon("file"));
        const by = c.kind === "system" || !c.last ? "" : c.me ? T("You") + ": " : c.by ? c.by + ": " : "";
        last.append(h("span", null, by + c.last));
      }
      const av = avatar(c.group ? { group: true, tone: c.tone } : c.person || { tone: "slate" });
      if (c.online) av.classList.add("is-online");
      const el = h("button.chat-item", { "data-chat-id": c.id, onclick: () => open(c.id) }, av,
        h("strong", null, c.name), h("time", null, dayName(c.at, true)), last,
        c.unread ? h("em", { "aria-label": T("{n} unread", { n: c.unread }) }, c.unread > 99 ? "99+" : String(c.unread)) : null);
      if (c.unread) el.classList.add("has-unread");
      if (cur && cur.id === c.id) { el.classList.add("is-open"); el.setAttribute("aria-current", "true"); }
      return el;
    }));
    if (!shown.length) list.append(h("div.chat-none", null, h("strong", null, T(chats.length ? "No chats found" : "No chats yet")),
      chats.length ? null : h("span", null, T("Start one with the button above."))));
    list.scrollTop = top;
    if (had) { const again = $('[data-chat-id="' + had + '"]', list); if (again) again.focus({ preventScroll: true }); }
    const n = chats.reduce((s, c) => s + c.unread, 0);
    document.dispatchEvent(new CustomEvent("chat:unread", { detail: n }));
    document.title = (n ? "(" + n + ") " : "") + document.title.replace(/^\(\d+\) /, "");
  }
  search.addEventListener("input", drawList);
  $$("[data-filter]").forEach((b) => b.addEventListener("click", () => {
    filter = b.dataset.filter;
    $$("[data-filter]").forEach((x) => x.setAttribute("aria-pressed", x === b));
    drawList();
  }));

  /* ---------------- opening a conversation ---------------- */
  let opening = 0;
  const drafts = new Map();
  async function open(id, quiet) {
    if (cur && cur.id === id && !quiet) { app.classList.add("is-talking"); return; }
    if (rec) stopRecording(false);
    keepDraft();
    const turn = ++opening;
    let d;
    try { d = await call("api/" + id + "/"); } catch (e) { if (turn === opening) { toast(e.message); } return; }
    if (turn !== opening) return;
    closeConversation();
    cur = { id: id, details: d.details, state: d.state, since: d.now, after: 0, more: d.more, nodes: new Map(), typedAt: 0 };
    cur.after = d.messages.length ? d.messages[d.messages.length - 1].id : 0;
    const c = chats.find((x) => x.id === id);
    if (c) c.unread = 0;
    app.classList.add("is-talking");
    $("[data-welcome]").hidden = true; room.hidden = false;
    d.messages.forEach((m) => addMessage(m));
    const fresh = d.messages.filter((m) => m.id > d.last_read && !m.me && m.kind !== "system" && !m.deleted);
    if (fresh.length) cur.newFrom = { id: fresh[0].id, n: fresh.length };
    tidy(); drawHead(); drawList();
    box.value = drafts.get(id) || ""; grow();
    const mark = $(".chat-new", thread);
    if (mark) thread.scrollTop = Math.max(0, mark.offsetTop - thread.clientHeight / 3); else toBottom();
    history.replaceState(null, "", ROOT + id + "/");
    if (window.matchMedia("(hover: hover)").matches) box.focus();
    pollSoon();
  }
  function keepDraft() { if (cur) { if (box.value.trim()) drafts.set(cur.id, box.value); else drafts.delete(cur.id); } }
  function closeConversation() {
    player.stop();
    if (cur) cur.nodes.forEach((n) => { if (n.blob) URL.revokeObjectURL(n.blob); });
    thread.replaceChildren(); setContext(null); infoPanel.hidden = true; $("[data-emoji-panel]").hidden = true;
    $("[data-jump]").hidden = true; missed = 0;
  }
  function back() {
    if (rec) stopRecording(false);
    keepDraft(); closeConversation(); cur = null; opening++;
    app.classList.remove("is-talking"); room.hidden = true; $("[data-welcome]").hidden = false;
    history.replaceState(null, "", ROOT); drawList();
  }
  $("[data-back]").addEventListener("click", back);

  function other() { return cur.details.members.find((m) => !m.me); }
  function drawHead() {
    const d = cur.details, s = cur.state, p = other(), status = $("[data-head-status]");
    $("[data-head-name]").textContent = d.group ? d.name : p ? p.name : T("Former employee");
    const av = avatar(d.group ? { group: true, tone: (chats.find((c) => c.id === cur.id) || {}).tone } : p || {});
    if (s.online) av.classList.add("is-online");
    $("[data-head-avatar]").replaceChildren(av);
    status.classList.toggle("is-typing", s.typing.length > 0);
    status.textContent = s.typing.length ? (d.group ? T("{names} typing…", { names: s.typing.slice(0, 3).join(", ") }) : T("typing…"))
      : d.group ? s.status : s.active === false ? T("No longer uses the system") : s.online ? T("online")
        : s.seen ? T("last seen {when}", { when: dayKey(s.seen) === dayKey(Date.now()) ? clock(s.seen) : dayName(s.seen).toLowerCase() + ", " + clock(s.seen) }) : p ? p.role : "";
    const closed = !d.group && (s.active === false || s.can_chat === false);
    $("[data-closed]").hidden = !closed; $("[data-compose]").hidden = closed || !!rec;
    if (closed) $("[data-closed]").textContent = T(s.active === false ? "This person no longer uses the system, so you cannot write to them." : "This person cannot use the chat, so you cannot write to them.");
    cur.nodes.forEach((n) => { if (n.m.me && n.m.id) markRead(n); });
  }

  /* ---------------- messages ---------------- */
  const LINK = /\bhttps?:\/\/[^\s<>"']+/g;
  function words(text) {
    const el = h("div.chat-words");
    let at = 0;
    for (const m of text.matchAll(LINK)) {
      const url = m[0].replace(/[.,;:!?)\]]+$/, "");
      el.append(text.slice(at, m.index), h("a", { href: url, target: "_blank", rel: "noopener noreferrer nofollow" }, url));
      at = m.index + url.length;
    }
    el.append(text.slice(at));
    if (/^(?:\p{Extended_Pictographic}|\p{Emoji_Modifier}|\u200d|\ufe0f|\s){1,12}$/u.test(text) && [...text].length <= 6) el.classList.add("is-big");
    return el;
  }
  function markRead(n) {
    const read = n.m.id <= cur.state.read;
    if (n.read === read) return;
    n.read = read;
    n.el.classList.toggle("is-read", read);
    const tick = $(".chat-tick", n.el);
    if (tick) tick.replaceChildren(icon(read ? "checks" : "check"));
  }
  function build(m) {
    if (m.kind === "system") return h("div.chat-note", null, m.text);
    const row = h("div.chat-row" + (m.me ? ".is-me" : "")), bubble = h("div.chat-bubble");
    const p = people.get(m.sender) || (cur.details.members.find((x) => x.id === m.sender)) || { initials: m.name.slice(0, 1), tone: "slate" };
    if (!m.me && cur.details.group) {
      row.append(avatar(p, "sm"));
      const name = h("span.chat-name.tone-" + p.tone, null, m.name);
      bubble.append(name);
    }
    if (m.deleted) {
      row.classList.add("is-gone");
      bubble.append(h("div.chat-words", null, T("This message was deleted")));
    } else {
      if (m.reply) bubble.append(h("button.chat-quote", { onclick: () => jumpTo(m.reply.id) },
        h("strong", null, m.reply.me ? T("You") : m.reply.name), h("span", null, m.reply.text)));
      if (m.kind === "voice") bubble.append(voice(m));
      if (m.kind === "image") {
        const img = h("img", { src: m.url, alt: m.file });
        img.addEventListener("load", () => { if (stuck) toBottom(); });
        bubble.append(h("button.chat-image", { onclick: () => zoom(m.url), "aria-label": m.file || T("Photo") }, img));
      }
      if (m.kind === "file") bubble.append(h("a.chat-doc", m.id ? { href: m.url, title: T("Download") } : {}, icon("file"),
        h("span", null, h("strong", null, m.file), h("small", null, fileSize(m.size)))));
      if (m.text) bubble.append(words(m.text));
    }
    const meta = h("span.chat-meta", null, h("span", null, clock(m.at)));
    if (m.me && !m.deleted) meta.append(h("span.chat-tick", null, icon(m.id ? "check" : "clock")));
    bubble.append(meta);
    row.append(bubble);
    if (m.id && !m.deleted) {
      row.append(h("span.chat-tools", null,
        h("button.chat-round", { ...label("Reply"), onclick: () => { setContext({ reply: m }); box.focus(); } }, icon("reply")),
        m.me && CAN.delete ? h("button.chat-round", { ...label("Delete"), onclick: () => remove(m) }, icon("trash")) : null));
      bubble.addEventListener("click", () => {
        const on = row.classList.contains("is-touched");
        $$(".is-touched", thread).forEach((x) => x.classList.remove("is-touched"));
        row.classList.toggle("is-touched", !on);
      });
    }
    return row;
  }
  /* Adds a message where its id belongs, or refreshes it when it is already there. */
  function addMessage(m, fresh) {
    const key = m.id || m.key, old = cur.nodes.get(key), waiting = m.id && m.key ? cur.nodes.get(m.key) : null;
    if (waiting) {  // ours, sent a moment ago: the real one takes its place
      cur.nodes.delete(m.key);
      if (waiting.blob) URL.revokeObjectURL(waiting.blob);
      if (old) { waiting.el.remove(); return false; }
    }
    if (old && !!old.m.deleted === !!m.deleted) return false;
    const node = { m: m, el: build(m) };
    if (fresh) node.el.classList.add("is-fresh");
    if (old || waiting) (old || waiting).el.replaceWith(node.el);
    else {
      let next = null;
      if (m.id) for (const n of cur.nodes.values()) if ((!n.m.id || n.m.id > m.id) && (!next || (n.m.id && (!next.m.id || n.m.id < next.m.id)))) next = n;
      thread.insertBefore(node.el, next ? next.el : null);
    }
    cur.nodes.set(key, node);
    if (m.me && m.id && !m.deleted) markRead(node);
    return !old;
  }
  /* Day headings, the "unread" line, and which bubbles start or end a run by one person. */
  function tidy() {
    $$(".chat-day, .chat-new, .chat-none", thread).forEach((x) => x.remove());
    const rows = [...cur.nodes.values()].sort((a, b) => (a.m.id || Infinity) - (b.m.id || Infinity) || a.m.at - b.m.at);
    rows.forEach((n, i) => {
      const before = rows[i - 1], after = rows[i + 1];
      const newDay = !before || dayKey(before.m.at) !== dayKey(n.m.at);
      const same = (a, b) => a && b && a.m.kind !== "system" && b.m.kind !== "system" && a.m.sender === b.m.sender &&
        Math.abs(a.m.at - b.m.at) < 300000 && dayKey(a.m.at) === dayKey(b.m.at);
      if (newDay) thread.insertBefore(h("div.chat-day", null, dayName(n.m.at)), n.el);
      if (cur.newFrom && cur.newFrom.id === n.m.id) thread.insertBefore(h("div.chat-new", null, T("{n} unread", { n: cur.newFrom.n })), n.el);
      n.el.classList.toggle("is-first", !same(before, n));
      n.el.classList.toggle("is-last", !same(n, after));
    });
    if (!rows.some((n) => n.m.kind !== "system")) thread.append(h("div.chat-none", null, h("span", null,
      cur.details.group ? T("The group is ready. Write the first message.") : T("Say hello to {name} 👋", { name: (other() || {}).name || "" }))));
  }
  let stuck = true, missed = 0;
  const atBottom = () => thread.scrollHeight - thread.scrollTop - thread.clientHeight < NEAR;
  function toBottom() { thread.scrollTop = thread.scrollHeight; stuck = true; missed = 0; drawJump(); }
  function drawJump() {
    const count = $("[data-jump-count]");
    $("[data-jump]").hidden = stuck; count.hidden = !missed; count.textContent = missed;
  }
  $("[data-jump]").addEventListener("click", toBottom);
  thread.addEventListener("scroll", () => {
    stuck = atBottom(); if (stuck) missed = 0;
    drawJump();
    if (thread.scrollTop < 80) older();
  });
  new ResizeObserver(() => { if (stuck) thread.scrollTop = thread.scrollHeight; }).observe(thread);
  async function older() {
    const c = cur;
    if (!c || !c.more || c.loading) return;
    c.loading = true;
    try {
      const ids = [...c.nodes.values()].map((n) => n.m.id).filter(Boolean);
      const d = await call("api/" + c.id + "/?before=" + Math.min(...ids));
      if (c !== cur) return;
      const height = thread.scrollHeight, top = thread.scrollTop;
      c.more = d.more; d.messages.forEach((m) => addMessage(m)); tidy();
      thread.scrollTop = top + thread.scrollHeight - height;
    } catch (e) { /* scrolling again asks again */ } finally { c.loading = false; }
  }
  async function jumpTo(id) {
    const c = cur;
    for (let i = 0; i < 15 && c === cur && !c.nodes.has(id) && c.more; i++) await older();
    const n = c === cur && c.nodes.get(id);
    if (!n) return;
    n.el.scrollIntoView({ block: "center", behavior: "smooth" });
    n.el.classList.add("is-flash"); setTimeout(() => n.el.classList.remove("is-flash"), 1500);
  }
  async function remove(m) {
    if (!await ask(T("Delete this message?"), T("It disappears for everyone in this chat."), T("Delete"))) return;
    try { gone((await call("api/messages/" + m.id + "/delete/", {})).message); pollSoon(); } catch (e) { toast(e.message); }
  }
  function gone(m) {
    const n = cur && cur.nodes.get(m.id);
    if (!n || n.m.deleted) return;
    if (player.id === m.id) player.stop();
    addMessage({ ...n.m, deleted: true, reply: null, text: "", key: null }); tidy();
  }
  function zoom(url) { const d = $("[data-photo]"); $("img", d).src = url; d.showModal(); }
  $("[data-photo]").addEventListener("click", (e) => { if (e.target.tagName !== "IMG") e.currentTarget.close(); });

  /* ---------------- playing voice notes: one at a time ---------------- */
  const player = {
    audio: new Audio(), id: null, ui: null, speed: 1, wanted: 0,
    async toggle(m, ui) {
      if (this.id === m.id) { if (this.audio.paused) this.audio.play().catch(() => {}); else this.audio.pause(); return; }
      await this.load(m, ui, 0);
    },
    async load(m, ui, at) {
      this.stop();
      this.id = m.id; this.ui = ui; this.seconds = m.seconds;
      ui.button.classList.add("is-loading");
      const node = cur.nodes.get(m.id);
      try {
        if (!node.blob) {
          const r = await fetch(m.url, { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } });
          if (!r.ok) throw new Error();
          node.blob = URL.createObjectURL(await r.blob());
        }
        if (this.id !== m.id) return;
        this.audio.src = node.blob; this.audio.playbackRate = this.speed;
        await this.audio.play();
        if (at) this.seek(at);
      } catch (e) { if (this.id === m.id) { this.stop(); toast(T("Something went wrong. Please try again.")); } }
      ui.button.classList.remove("is-loading");
    },
    seek(ratio) { try { this.audio.currentTime = ratio * this.seconds; } catch (e) { /* not seekable yet */ } this.paint(); },
    stop() {
      this.audio.pause();
      if (this.ui) this.ui.reset();
      this.id = this.ui = null;
    },
    paint() {
      if (!this.ui) return;
      this.ui.show(Math.min(1, this.audio.currentTime / this.seconds), this.audio.currentTime, !this.audio.paused);
      if (!this.audio.paused) requestAnimationFrame(() => this.paint());
    }
  };
  ["play", "pause"].forEach((e) => player.audio.addEventListener(e, () => player.paint()));
  player.audio.addEventListener("ended", () => player.stop());
  function voice(m) {
    const bars = (m.peaks && m.peaks.length ? m.peaks : Array(REC_BARS).fill(8)).map((v) => { const i = h("i"); i.style.height = 10 + (v / 31) * 90 + "%"; return i; });
    const button = h("button.chat-play", label("Play"), icon("play")), wave = h("span.chat-wave", null, ...bars);
    const time = h("span", null, mmss(m.seconds)), speed = h("button", { ...label("Playing speed"), hidden: "" }, player.speed + "×");
    const ui = {
      button: button,
      show(ratio, now, playing) {
        bars.forEach((b, i) => b.classList.toggle("is-on", (i + .5) / bars.length <= ratio));
        time.textContent = mmss(now); speed.hidden = false;
        if (button.dataset.on !== String(playing)) { button.dataset.on = playing; button.replaceChildren(icon(playing ? "pause" : "play")); button.setAttribute("aria-label", T(playing ? "Pause" : "Play")); }
      },
      reset() { this.show(0, 0, false); time.textContent = mmss(m.seconds); speed.hidden = true; button.classList.remove("is-loading"); }
    };
    const el = h("div.chat-voice", { onclick: (e) => e.stopPropagation() }, button, wave, h("span.chat-voice-side", null, time, speed));
    if (!m.id) return el;  // still being sent
    button.addEventListener("click", () => player.toggle(m, ui));
    wave.addEventListener("click", (e) => {
      const r = wave.getBoundingClientRect(), at = Math.min(.98, Math.max(0, (e.clientX - r.left) / r.width));
      if (player.id === m.id) player.seek(at); else player.load(m, ui, at);
    });
    speed.addEventListener("click", () => {
      player.speed = { 1: 1.5, 1.5: 2, 2: 1 }[player.speed]; player.audio.playbackRate = player.speed; speed.textContent = player.speed + "×";
    });
    return el;
  }

  /* ---------------- writing and sending ---------------- */
  let attached = null;  // {reply: message} or {file: File}, shown above the text box
  let fileUrl = null;
  function setContext(c) {
    attached = c;
    if (fileUrl) { URL.revokeObjectURL(fileUrl); fileUrl = null; }
    context.hidden = !c; context.replaceChildren();
    if (c && c.file) {
      const photo = c.file.type.startsWith("image/");
      if (photo) { fileUrl = URL.createObjectURL(c.file); context.append(h("img", { src: fileUrl, alt: "" })); } else context.append(icon("file"));
      context.append(h("span", null, h("strong", null, c.file.name), h("small", null, fileSize(c.file.size))));
    } else if (c) {
      const m = c.reply, text = m.kind === "voice" ? T("Voice note") : m.text || (m.kind === "image" ? T("Photo") : m.file);
      context.append(h("span", null, h("strong", null, m.me ? T("You") : m.name), h("small", null, text)));
    }
    if (c) context.append(h("button.chat-round", { ...label("Cancel"), onclick: () => setContext(null) }, icon("x")));
    buttons();
    if (stuck) toBottom();
  }
  function buttons() {
    const ready = box.value.trim() !== "" || !!(attached && attached.file);
    $("[data-send]").hidden = !ready && CAN.voice; $("[data-mic]").hidden = ready || !CAN.voice;
  }
  function grow() { box.style.height = "42px"; box.style.height = Math.min(140, box.scrollHeight + 2) + "px"; buttons(); }
  box.addEventListener("input", () => {
    grow();
    if (cur && box.value.trim() && Date.now() - cur.typedAt > 3000) { cur.typedAt = Date.now(); cur.typing = true; pollSoon(); }
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.matchMedia("(hover: hover)").matches) { e.preventDefault(); submit(); }
    if (e.key === "Escape" && attached) setContext(null);
  });
  $("[data-compose]").addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  function choose(file) {
    if (!file || !CAN.file) return;
    if (file.size > 25 * 1024 * 1024) { toast(T("The file must be smaller than 25 MB.")); return; }
    setContext({ file: file }); box.focus();
  }
  $("[data-file]").addEventListener("change", (e) => { choose(e.target.files[0]); e.target.value = ""; });
  box.addEventListener("paste", (e) => { const f = e.clipboardData && e.clipboardData.files[0]; if (f) { e.preventDefault(); choose(f); } });
  room.addEventListener("dragover", (e) => e.preventDefault());
  room.addEventListener("drop", (e) => { e.preventDefault(); if (cur && !rec && !$("[data-compose]").hidden) choose(e.dataTransfer.files[0]); });

  function submit() {
    const text = box.value.trim(), a = attached || {};
    if (!cur || (!text && !a.file)) return;
    box.value = ""; drafts.delete(cur.id); setContext(null); grow(); box.focus(); $("[data-emoji-panel]").hidden = true;
    const photo = a.file && /^image\/(png|jpeg)$/.test(a.file.type);
    post({ kind: a.file ? (photo ? "image" : "file") : "text", text: text, file: a.file ? a.file.name : "", size: a.file ? a.file.size : 0 },
      { text: text, file: a.file, reply_to: a.reply && a.reply.id }, a.reply);
  }
  /* Shows the message at once, then sends it; if that fails it stays, to be tried again. */
  function post(shown, fields, reply) {
    const c = cur, key = Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
    const m = { ...shown, id: null, key: key, me: true, sender: DATA.me, name: "", at: Date.now() };
    let blob = null;
    if (shown.kind === "image") m.url = blob = URL.createObjectURL(fields.file);
    if (reply) m.reply = { id: reply.id, me: reply.me, name: reply.name, text: reply.kind === "voice" ? T("Voice note") : reply.text || reply.file || T("Photo") };
    cur.newFrom = null;
    addMessage(m, true); c.nodes.get(key).blob = blob; tidy(); toBottom();
    const go = async () => {
      const form = new FormData();
      form.append("key", key);
      Object.entries(fields).forEach(([k, v]) => { if (v) { if (v instanceof Blob) form.append(k, v, v.name || "voice"); else form.append(k, v); } });
      try {
        const d = await call("api/" + c.id + "/send/", form);
        if (c === cur) { addMessage(d.message); tidy(); if (stuck) toBottom(); }
        pollSoon();
      } catch (e) {
        const n = c === cur && c.nodes.get(key);
        if (!n) { toast(e.message); return; }
        if (e.status === 400) toast(e.message);
        n.el.classList.add("is-failed");
        const bubble = $(".chat-bubble", n.el), note = h("div.chat-fail", null, T("Not sent. Tap to try again."));
        bubble.append(note);
        bubble.addEventListener("click", () => { note.remove(); n.el.classList.remove("is-failed"); go(); }, { once: true });
      }
    };
    go();
  }

  const EMOJI = [..."😀😂🤣😊😍😘😎🤔😅😉🙂🙃😇🥰😋😜🤗🤩😏😴😢😭😡😱🥳😬🙄😔🤝👍👎👏🙏💪👌✌👋🙌🔥🎉✅❌⭐💯💡📌📎📅📞💰📈📝⏰🚗🏠☕🍽🎂🌍❤💙💛💚💔"];
  $("[data-emoji-panel]").append(...EMOJI.map((e) => h("button", { onclick: () => { box.setRangeText(e, box.selectionStart, box.selectionEnd, "end"); grow(); box.focus(); } }, e)));
  $("[data-emoji]").addEventListener("click", () => { const p = $("[data-emoji-panel]"); p.hidden = !p.hidden; });
  document.addEventListener("click", (e) => { if (!e.target.closest("[data-emoji], [data-emoji-panel]")) $("[data-emoji-panel]").hidden = true; });

  /* ---------------- recording a voice note ---------------- */
  let rec = null, asking = false;
  const TYPES = ["audio/mp4;codecs=mp4a.40.2", "audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"];
  async function record() {
    if (!cur || rec || asking || !CAN.voice) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { toast(T(window.isSecureContext ? "This browser cannot record voice notes." : "The microphone is not available. Open the system with https and allow the microphone in your browser.")); return; }
    if (!window.MediaRecorder) { toast(T("This browser cannot record voice notes.")); return; }
    const c = cur;
    let stream;
    asking = true;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) { toast(T(e.name === "NotFoundError" ? "No microphone was found on this device." : "Allow the microphone in your browser to record a voice note.")); return; }
    finally { asking = false; }
    if (c !== cur) { stream.getTracks().forEach((t) => t.stop()); return; }
    player.stop();
    const type = TYPES.find((t) => MediaRecorder.isTypeSupported(t));
    const r = rec = { stream: stream, chunks: [], levels: [], reply: attached && attached.reply, started: performance.now(), send: false };
    r.recorder = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 32000 } : {});
    r.recorder.ondataavailable = (e) => { if (e.data.size) r.chunks.push(e.data); };
    r.recorder.onstop = () => finished(r);
    const Ctx = window.AudioContext || window.webkitAudioContext;
    r.ctx = new Ctx();
    const analyser = r.ctx.createAnalyser(), data = new Uint8Array(analyser.fftSize = 1024);
    r.ctx.createMediaStreamSource(stream).connect(analyser);
    r.recorder.start(1000);
    $("[data-compose]").hidden = true; $("[data-record]").hidden = false; $("[data-record-send]").focus();
    const wave = $("[data-record-wave]");
    wave.replaceChildren(); $("[data-record-time]").textContent = "0:00";
    r.timer = setInterval(() => {
      analyser.getByteTimeDomainData(data);
      let peak = 0;
      for (const v of data) peak = Math.max(peak, Math.abs(v - 128));
      const level = Math.min(31, Math.round(Math.sqrt(peak / 128) * 31)), bar = h("i");
      r.levels.push(level); bar.style.height = 8 + (level / 31) * 92 + "%";
      wave.append(bar); if (wave.childElementCount > 160) wave.firstChild.remove();
      const s = (performance.now() - r.started) / 1000;
      $("[data-record-time]").textContent = mmss(Math.floor(s));
      if (s >= DATA.maxVoice) stopRecording(true);
    }, 100);
  }
  function stopRecording(send) {
    const r = rec;
    if (!r) return;
    rec = null;
    r.send = send; r.seconds = (performance.now() - r.started) / 1000;
    clearInterval(r.timer);
    if (r.recorder.state !== "inactive") r.recorder.stop();
    r.stream.getTracks().forEach((t) => t.stop());
    r.ctx.close();
    $("[data-record]").hidden = true; $("[data-compose]").hidden = false; box.focus();
  }
  function finished(r) {
    if (!r.send || !cur) return;
    const blob = new Blob(r.chunks, { type: r.recorder.mimeType });
    if (r.seconds < .7 || !blob.size) { toast(T("Hold on, the recording was too short.")); return; }
    const peaks = Array.from({ length: REC_BARS }, (_, i) => {
      const a = Math.floor(i * r.levels.length / REC_BARS), b = Math.max(a + 1, Math.floor((i + 1) * r.levels.length / REC_BARS));
      return Math.max(0, ...r.levels.slice(a, b));
    });
    const seconds = Math.max(1, Math.round(r.seconds));
    if (r.reply) setContext(null);
    post({ kind: "voice", text: "", seconds: seconds, peaks: peaks }, { voice: blob, seconds: seconds, peaks: peaks.join(","), reply_to: r.reply && r.reply.id }, r.reply);
  }
  $("[data-mic]").addEventListener("click", record);
  $("[data-record-cancel]").addEventListener("click", () => stopRecording(false));
  $("[data-record-send]").addEventListener("click", () => stopRecording(true));
  document.addEventListener("keydown", (e) => { if (rec && e.key === "Escape") stopRecording(false); });
  window.addEventListener("pagehide", () => stopRecording(false));

  /* ---------------- choosing people: new chat, new group, more members ---------------- */
  /* mode: "chat" (tap one), "group" (tick several, then name it), "add" (tick several) */
  function pick(mode) {
    const skip = new Set(mode === "add" ? cur.details.members.map((m) => m.id) : [DATA.me]);
    const chosen = new Map(), several = mode !== "chat", target = cur && cur.id;
    const rows = h("div.chat-people"), chips = h("div.chat-chips", { hidden: "" }), q = h("input", { type: "search", placeholder: T("Type a name to search…"), "aria-label": T("Type a name to search…"), autocomplete: "off" });
    const go = h("button.btn.btn-primary", { disabled: "" }, T(mode === "add" ? "Add" : "Create group"));
    const name = mode === "group" ? h("input.chat-field", { type: "text", maxlength: 80, placeholder: T("Group name"), "aria-label": T("Group name") }) : null;
    const close = () => { drawer.hidden = true; drawer.replaceChildren(); };
    const sync = () => {
      chips.hidden = !chosen.size;
      chips.replaceChildren(...[...chosen.values()].map((p) => h("button", { ...label("Remove"), onclick: () => { chosen.delete(p.id); sync(); draw(); } }, p.name, icon("x"))));
      go.disabled = !chosen.size || (name && !name.value.trim());
    };
    const draw = () => {
      const parts = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const hits = DATA.people.filter((p) => !skip.has(p.id) && parts.every((w) => (p.name + " " + p.role).toLowerCase().includes(w)));
      rows.replaceChildren();
      if (mode === "chat" && !parts.length && CAN.group) rows.append(h("button.chat-person", { onclick: () => pick("group") }, avatar({ group: true, tone: "amber" }), h("span", null, h("strong", null, T("New group")))));
      rows.append(...hits.map((p) => {
        const el = h("button.chat-person", several ? { role: "checkbox", "aria-checked": chosen.has(p.id) } : {}, avatar(p),
          h("span", null, h("strong", null, p.name), h("small", null, p.role)), several ? h("span.chat-check", null, icon("check")) : null);
        el.addEventListener("click", async () => {
          if (several) { if (chosen.has(p.id)) chosen.delete(p.id); else chosen.set(p.id, p); el.setAttribute("aria-checked", chosen.has(p.id)); sync(); return; }
          try { const d = await call("api/direct/", { user: p.id }); close(); await open(d.id); } catch (e) { toast(e.message); }
        });
        return el;
      }));
      if (!hits.length) rows.append(h("div.chat-none", null, T("No one matches that name.")));
    };
    q.addEventListener("input", draw);
    if (name) { name.addEventListener("input", sync); name.addEventListener("keydown", (e) => { if (e.key === "Enter" && !go.disabled) go.click(); }); }
    go.addEventListener("click", async () => {
      go.disabled = true;
      try {
        if (mode === "add") { const d = await call("api/" + target + "/group/add/", { people: [...chosen.keys()] }); close(); if (cur && cur.id === target) { cur.details = d.details; drawInfo(); pollSoon(); } }
        else { const d = await call("api/groups/", { name: name.value, people: [...chosen.keys()] }); close(); await open(d.id); }
      } catch (e) { toast(e.message); sync(); }
    });
    drawer.replaceChildren(...[
      h("header.chat-drawer-head", null, h("button.chat-round", { ...label("Cancel"), onclick: () => (mode === "group" ? pick("chat") : close()) }, icon("back")),
        h("h2", null, T({ chat: "New chat", group: "New group", add: "Add people" }[mode]))),
      h("label.chat-search", null, icon("search"), q), several ? chips : null, rows,
      several ? h("footer.chat-drawer-foot", null, name || "", go) : null].filter(Boolean));
    drawer.hidden = false; draw(); q.focus();
    if (mode === "add") app.classList.remove("is-talking");
  }
  drawer.addEventListener("keydown", (e) => { if (e.key === "Escape") { drawer.hidden = true; } });
  $$("[data-new]").forEach((b) => b.addEventListener("click", () => { app.classList.remove("is-talking"); pick("chat"); }));

  /* ---------------- details of a person or group ---------------- */
  async function act(action, data) {
    const id = cur.id;
    try {
      const d = await call("api/" + id + "/group/" + action + "/", data || {});
      if (!cur || cur.id !== id) return;
      if (d.left) { chats = chats.filter((c) => c.id !== id); back(); pollSoon(); return; }
      cur.details = d.details; drawHead(); drawInfo(); pollSoon();
    } catch (e) { toast(e.message); }
  }
  function drawInfo(renaming) {
    const d = cur.details, p = other(), top = h("div.chat-info-top");
    const c = chats.find((x) => x.id === cur.id) || {};
    top.append(avatar(d.group ? { group: true, tone: c.tone } : p || {}, "xl"));
    if (renaming) {
      const field = h("input.chat-field", { type: "text", maxlength: 80, "aria-label": T("Group name") });
      field.value = d.name;
      const form = h("form.chat-rename", { onsubmit: (e) => { e.preventDefault(); act("rename", { name: field.value }); } }, field, h("span", null,
        h("button.btn.btn-ghost.btn-sm", { onclick: () => drawInfo() }, T("Cancel")), " ", h("button.btn.btn-primary.btn-sm", { onclick: () => form.requestSubmit() }, T("Save"))));
      top.append(form);
      setTimeout(() => field.select(), 0);
    } else {
      top.append(h("h2", null, d.group ? d.name : p ? p.name : T("Former employee")), h("small", null, d.group ? cur.state.status : p ? p.role : ""));
      if (d.group && d.admin) top.append(h("button.btn.btn-outline.btn-sm", { onclick: () => drawInfo(true) }, T("Rename")));
    }
    infoPanel.replaceChildren(h("header.chat-drawer-head", null, h("button.chat-round", { ...label("Cancel"), onclick: () => { infoPanel.hidden = true; } }, icon("x")), h("h2", null, T(d.group ? "Group info" : "Contact info"))), top);
    if (d.group) {
      infoPanel.append(h("h3", null, T("Members") + " · " + d.members.length, d.admin ? h("button.chat-link", { onclick: () => pick("add") }, "+ " + T("Add people")) : null));
      infoPanel.append(h("div.chat-people", null, ...d.members.map((m) => {
        const row = h("div.chat-person", null, avatar(m), h("span", null, h("strong", null, m.me ? T("You") : m.name), h("small", null, m.active ? m.role : T("No longer uses the system"))), m.admin ? h("span.chat-tag", null, T("Admin")) : null);
        if (d.admin && !m.me) row.append(h("span.chat-person-acts", null,
          m.admin ? null : h("button.chat-link", { onclick: () => act("admin", { user: m.id }) }, T("Make admin")),
          h("button.chat-link.is-danger", { onclick: async () => { if (await ask(T("Remove {name} from the group?", { name: m.name }), "", T("Remove"))) act("remove", { user: m.id }); } }, T("Remove"))));
        return row;
      })));
      infoPanel.append(h("button.btn.btn-ghost.danger-outline.chat-leave", { onclick: async () => { if (await ask(T("Leave this group?"), T("You will no longer see its messages."), T("Leave group"))) act("leave"); } }, T("Leave group")));
    }
    infoPanel.hidden = false;
  }
  $$("[data-info]").forEach((b) => b.addEventListener("click", async () => {
    if (!infoPanel.hidden) { infoPanel.hidden = true; return; }
    const c = cur;
    try { const d = await call("api/" + c.id + "/info/"); if (c === cur) { cur.details = d.details; drawHead(); drawInfo(); } } catch (e) { toast(e.message); }
  }));

  /* ---------------- news from the server ---------------- */
  /* Often while people are talking, less when it is quiet, rarely when the tab is hidden. */
  let timer = null, busy = false, again = false, lastNews = Date.now();
  function pollSoon() { if (busy) { again = true; return; } clearTimeout(timer); timer = setTimeout(poll, 60); }
  function next() {
    const quiet = Date.now() - lastNews;
    timer = setTimeout(poll, again ? 60 : document.hidden ? 20000 : quiet < 60000 ? 2500 : 6000);
    again = false;
  }
  async function poll() {
    busy = true; clearTimeout(timer);
    const c = cur, body = {};
    if (c) {
      Object.assign(body, { c: c.id, after: c.after, since: c.since });
      if (!document.hidden) body.read = c.after;
      if (c.typing) { body.typing = 1; c.typing = false; }
    }
    try {
      const d = await call("api/poll/", body, true);
      $("[data-offline]").hidden = true;
      if (c && c === cur) {
        if (d.gone) { toast(T("You are no longer in this group.")); chats = d.chats; back(); }
        else {
          const wasStuck = stuck;
          let added = 0, changed = false;
          d.messages.forEach((m) => {
            c.after = Math.max(c.after, m.id);
            if (addMessage(m, true)) { changed = true; if (!m.me) added++; }
            if (m.kind === "system") c.stale = true;
          });
          (d.deleted || []).forEach((id) => gone({ id: id }));
          c.since = d.now; c.state = d.state;
          if (changed) { tidy(); lastNews = Date.now(); if (wasStuck) toBottom(); else { missed += added; drawJump(); } }
          if (d.messages.length === 100) again = true;
          if (added && !document.hidden) again = true;  // tells the server they were read
          if (c.stale) { c.stale = false; call("api/" + c.id + "/info/", null, true).then((x) => { if (c === cur) { c.details = x.details; drawHead(); if (!infoPanel.hidden && !$(".chat-rename", infoPanel)) drawInfo(); } }).catch(() => {}); }
          drawHead();
        }
      }
      chats = d.chats;
      const mine = cur && chats.find((x) => x.id === cur.id);
      if (mine && !document.hidden) mine.unread = 0;
      drawList();
    } catch (e) {
      if (e.status === 403) { window.location.reload(); return; }  // the chat was taken away meanwhile
      const o = $("[data-offline]");
      o.textContent = T("You are offline. Trying again…"); o.hidden = false;
    }
    busy = false; next();
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollSoon(); });
  window.addEventListener("online", pollSoon);

  drawList();
  if (DATA.open) open(DATA.open); else next();
})();
