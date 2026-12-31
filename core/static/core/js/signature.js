/* Signature pads: draw with mouse, finger or pen; the drawing goes into a hidden field. */
(function () {
  document.querySelectorAll("[data-signature]").forEach(function (box) {
    var canvas = box.querySelector("[data-signature-pad]");
    var data = box.querySelector("input[name$='signature_data']");
    var file = box.querySelector("input[type=file]");
    var ctx = canvas.getContext("2d");
    var drawing = false, last = null;
    ctx.lineWidth = 3; ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = "#0b1f66";

    function point(e) {
      var r = canvas.getBoundingClientRect();
      return [(e.clientX - r.left) * canvas.width / r.width, (e.clientY - r.top) * canvas.height / r.height];
    }
    function line(a, b) { ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke(); }
    function clear() { ctx.clearRect(0, 0, canvas.width, canvas.height); data.value = ""; }

    canvas.addEventListener("pointerdown", function (e) {
      e.preventDefault(); drawing = true; last = point(e); line(last, last);
      canvas.setPointerCapture(e.pointerId); if (file) file.value = "";
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!drawing) return;
      var next = point(e); line(last, next); last = next;
    });
    ["pointerup", "pointercancel"].forEach(function (name) {
      canvas.addEventListener(name, function () {
        if (drawing) { drawing = false; data.value = canvas.toDataURL("image/png"); }
      });
    });
    box.querySelector("[data-signature-clear]").addEventListener("click", clear);
    if (file) file.addEventListener("change", clear);
    // A drawing survives a form that came back with errors.
    if (data.value) {
      var image = new Image();
      image.onload = function () { ctx.drawImage(image, 0, 0); };
      image.src = data.value;
    }
  });
})();
