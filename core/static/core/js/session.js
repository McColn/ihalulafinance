/* Signs out after 10 minutes without activity. While the person is using the page
   (typing a long form too) the server is told, so the session stays open. */
(function () {
  var form = document.getElementById("idle-session");
  if (!form) return;
  var lastPing = Date.now(), active = false;
  var csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  ["mousemove", "mousedown", "keydown", "scroll", "touchstart", "input"].forEach(function (name) {
    window.addEventListener(name, function () { active = true; }, { capture: true, passive: true });
  });
  function leave() {
    window.location.href = form.dataset.signin + "?next=" + encodeURIComponent(window.location.pathname);
  }
  function handle(response) {
    if (response.status === 401 || response.redirected) { leave(); return null; }
    return response.ok ? response.json() : null;
  }
  setInterval(function () {
    if (active && Date.now() - lastPing > 30000) {
      active = false;
      lastPing = Date.now();
      fetch(form.action, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf } })
        .then(handle).catch(function () {});
    } else {
      fetch(form.dataset.status, { credentials: "same-origin" }).then(handle)
        .then(function (data) { if (data && data.remaining <= 0) leave(); }).catch(function () {});
    }
  }, 15000);
})();
