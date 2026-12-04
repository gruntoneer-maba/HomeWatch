// Settings pages: slider read-outs, camera connection test, and the detection-zone editor.
(() => {
  const fmt = {
    "%": (v) => `${Math.round(v * 100)}%`, pct: (v) => `${(+v).toFixed(2).replace(/\.?0+$/, "")}%`,
    n: (v) => `${v}/s`, fps: (v) => `${v} fps`, s: (v) => `${v} s`, px: (v) => `${v} px`, "2": (v) => (+v).toFixed(2),
    min: (v) => v >= 60 ? `${Math.floor(v / 60)} min${v % 60 ? ` ${v % 60} s` : ""}` : `${v} s`,
  };
  for (const r of document.querySelectorAll("input[type=range][data-out]")) {
    const out = r.parentElement.querySelector("output");
    const f = fmt[r.dataset.out] || ((v) => v);
    const paint = () => { out.textContent = f(r.value); };
    r.addEventListener("input", paint); paint();
  }

  // connection test
  const testBtn = document.querySelector("[data-test]");
  if (testBtn) {
    const form = testBtn.closest("form");
    const msg = document.querySelector("[data-test-msg]");
    const img = document.querySelector("[data-test-img]");
    testBtn.addEventListener("click", async () => {
      msg.textContent = "Connecting…"; msg.style.color = ""; img.hidden = true;
      const fd = new FormData();
      fd.append("url", form.url.value); fd.append("password", form.password.value);
      fd.append("slug", form.old_slug.value); fd.append("csrf", window.hwCsrf());
      try {
        const r = await fetch("/settings/cameras/test", {method: "POST", body: fd});
        if (r.ok) {
          img.src = URL.createObjectURL(await r.blob()); img.hidden = false;
          msg.textContent = "Connected. This is what the camera sees."; msg.style.color = "var(--ok)";
        } else {
          msg.textContent = (await r.json().catch(() => ({}))).error || "Couldn't connect."; msg.style.color = "var(--bad)";
        }
      } catch (e) { msg.textContent = "Couldn't reach HomeWatch."; msg.style.color = "var(--bad)"; }
    });
  }

  // detection zone: click to add corners, drag to move them
  const box = document.querySelector("[data-zone]");
  if (!box) return;
  const input = document.querySelector("[data-zone-input]");
  const svg = box.querySelector("svg");
  const W = 1000, H = 562.5;
  let pts = [];
  try { pts = JSON.parse(input.value || "[]") || []; } catch (e) { pts = []; }
  const save = () => { input.value = pts.length >= 3 ? JSON.stringify(pts.map(([x, y]) => [+x.toFixed(4), +y.toFixed(4)])) : ""; };
  function draw() {
    const P = pts.map(([x, y]) => `${x * W},${y * H}`).join(" ");
    svg.innerHTML = (pts.length >= 2 ? `<polygon points="${P}"/>` : "") +
      pts.map(([x, y], i) => `<circle cx="${x * W}" cy="${y * H}" r="7" data-i="${i}"/>`).join("");
  }
  const at = (e) => {
    const r = box.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
  };
  let drag = null;
  svg.addEventListener("pointerdown", (e) => {
    const c = e.target.closest("circle");
    if (c) { drag = +c.dataset.i; svg.setPointerCapture(e.pointerId); return; }
    pts.push(at(e)); save(); draw();
  });
  svg.addEventListener("pointermove", (e) => { if (drag !== null) { pts[drag] = at(e); draw(); } });
  svg.addEventListener("pointerup", () => { if (drag !== null) { drag = null; save(); } });
  document.querySelector("[data-zone-undo]").addEventListener("click", () => { pts.pop(); save(); draw(); });
  document.querySelector("[data-zone-clear]").addEventListener("click", () => { pts = []; save(); draw(); });
  draw();
})();
