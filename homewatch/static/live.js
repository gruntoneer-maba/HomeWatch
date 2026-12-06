// Live pictures and the Live view wall.
//  - <img data-live="stream">: continuous MJPEG video, falling back to refreshed pictures if the
//    server has no free live slot.  <img data-live="poll">: a picture refreshed every data-every ms.
//  - #wall: grids of 1-16 cameras. Small grids get continuous video; big grids get small pictures
//    refreshed quickly, which costs the server nothing between requests.
(() => {
  const SIZES = [320, 480, 640, 960, 1280];
  const pickWidth = (el) => {
    const want = (el.clientWidth || 480) * (window.devicePixelRatio || 1);
    return SIZES.find((s) => s >= want) || 1280;
  };

  function poll(img, every) {
    stopImg(img);
    const token = {};
    img._hw = token;
    const slug = img.dataset.slug;
    const tile = img.closest(".tile");
    let fails = 0;
    const tick = () => {
      if (img._hw !== token) return;
      if (document.hidden) return (token.t = setTimeout(tick, every));
      const w = img.dataset.w || pickWidth(img);
      const probe = new Image();
      probe.onload = () => {
        if (img._hw !== token) return;
        img.src = probe.src; fails = 0;
        img.classList.remove("waiting"); tile && tile.classList.remove("nosignal", "waiting");
        token.t = setTimeout(tick, every);
      };
      probe.onerror = () => {
        if (img._hw !== token) return;
        fails++;
        tile && tile.classList.add(fails > 2 ? "nosignal" : "waiting");
        token.t = setTimeout(tick, Math.min(every * 4, 5000));
      };
      probe.src = `/live/${encodeURIComponent(slug)}.jpg?w=${w}&t=${Date.now()}`;
    };
    tick();
  }

  function stream(img, fallbackEvery) {
    stopImg(img);
    const token = {};
    img._hw = token;
    img.onerror = () => {
      if (img._hw !== token) return;
      const note = img.parentElement.querySelector(".livenote");
      if (note) note.hidden = false;
      poll(img, fallbackEvery || 1000);
    };
    img.onload = () => { const t = img.closest(".tile"); t && t.classList.remove("nosignal"); };
    // A fresh address every time: with the same address the browser reuses the last picture it has
    // (from the stream that was just closed) instead of opening a new stream, and the tile freezes.
    img.src = `/stream/${encodeURIComponent(img.dataset.slug)}?t=${Date.now()}`;
  }

  function stopImg(img) {
    if (img._hw && img._hw.t) clearTimeout(img._hw.t);
    img._hw = null;
    img.onerror = img.onload = null;
    if (img.src && img.src.includes("/stream/")) img.removeAttribute("src"); // closes the MJPEG connection
  }

  window.hwLive = {poll, stream, stopImg};

  // simple pictures on the dashboard / camera page
  for (const img of document.querySelectorAll("img[data-live]")) {
    if (img.closest("#wall")) continue;
    if (img.dataset.live === "stream") stream(img, 1000);
    else poll(img, parseInt(img.dataset.every || "1000", 10));
  }

  // ------------------------------------------------------------------ the wall
  const wall = document.getElementById("wall");
  const dataEl = document.getElementById("wall-data");
  if (!dataEl) return;
  const D = JSON.parse(dataEl.textContent);
  const store = window.hwStore || {get() {}, set() {}};

  // Layouts: grid size plus "big" tiles (column span, row span) placed first; the rest fill in.
  const LAYOUTS = {
    1: {c: 1, r: 1, big: []},
    2: {c: 2, r: 1, big: []},
    3: {c: 3, r: 2, big: [[2, 2]]},
    4: {c: 2, r: 2, big: []},
    6: {c: 3, r: 3, big: [[2, 2]]},
    8: {c: 4, r: 4, big: [[3, 3]]},
    10: {c: 4, r: 4, big: [[2, 2], [2, 2]]},
    12: {c: 4, r: 3, big: []},
    14: {c: 5, r: 4, big: [[2, 2], [2, 2]]},
    16: {c: 4, r: 4, big: []},
  };

  // layout picker icons
  for (const b of document.querySelectorAll("[data-layout]")) {
    const L = LAYOUTS[b.dataset.layout];
    const cells = [];
    const taken = new Set();
    let bi = 0;
    for (let y = 0; y < L.r; y++) for (let x = 0; x < L.c; x++) {
      if (taken.has(`${x},${y}`)) continue;
      let w = 1, h = 1;
      if (bi < L.big.length && x + L.big[bi][0] <= L.c && y + L.big[bi][1] <= L.r) { [w, h] = L.big[bi]; bi++; }
      for (let dy = 0; dy < h; dy++) for (let dx = 0; dx < w; dx++) taken.add(`${x + dx},${y + dy}`);
      cells.push([x, y, w, h]);
    }
    const gw = 22 / L.c, gh = 16 / L.r;
    b.innerHTML = `<svg viewBox="-1 -1 24 18">${cells.map(([x, y, w, h]) =>
      `<rect x="${x * gw + .6}" y="${y * gh + .6}" width="${w * gw - 1.2}" height="${h * gh - 1.2}" rx=".8"/>`).join("")}</svg>`;
  }
  if (!wall) return;

  const all = D.cameras.map((c) => c.slug);
  const names = Object.fromEntries(D.cameras.map((c) => [c.slug, c.name]));
  const saved = (() => { try { return JSON.parse(store.get("hw-wall") || "{}"); } catch (e) { return {}; } })();
  const state = {
    layout: LAYOUTS[saved.layout] && !new URL(location).searchParams.get("layout") ? saved.layout : D.layout,
    order: Array.isArray(saved.order) ? saved.order : [],
    page: 0, solo: null, view: "", cycle: null,
    fill: !!saved.fill,
  };
  // keep the order in sync with the cameras that exist now
  const normalise = (order) => {
    const seen = new Set();
    const out = order.filter((s) => s === null || (all.includes(s) && !seen.has(s) && seen.add(s)));
    for (const s of all) if (!seen.has(s)) out.push(s);
    while (out.length && out[out.length - 1] === null) out.pop();
    return out;
  };
  state.order = normalise(state.order);
  const persist = () => store.set("hw-wall", JSON.stringify({layout: state.layout, order: state.order, fill: state.fill}));

  function render() {
    const L = LAYOUTS[state.layout];
    const n = state.layout;
    const pages = Math.max(1, Math.ceil(state.order.length / n));
    state.page = Math.min(state.page, pages - 1);
    for (const img of wall.querySelectorAll("img")) stopImg(img);
    wall.innerHTML = "";
    wall.className = `wall n${n}${state.fill ? " fill" : ""}${state.solo ? " has-solo" : ""}`;
    wall.style.gridTemplateColumns = `repeat(${L.c}, minmax(0, 1fr))`;
    wall.style.gridTemplateRows = `repeat(${L.r}, minmax(0, 1fr))`;
    wall.style.gridAutoFlow = "dense";
    const slots = state.order.slice(state.page * n, state.page * n + n);
    while (slots.length < n) slots.push(null);
    const useStream = n <= D.maxStream;
    slots.forEach((slug, i) => {
      const t = document.createElement("div");
      t.className = "tile";
      t.dataset.index = state.page * n + i;
      if (i < L.big.length) { t.style.gridColumn = `span ${L.big[i][0]}`; t.style.gridRow = `span ${L.big[i][1]}`; }
      if (!slug) {
        t.classList.add("empty");
        t.innerHTML = `<select aria-label="Choose a camera for this tile"><option value="">Choose a camera…</option>${
          all.map((s) => `<option value="${s}">${escapeHtml(names[s])}</option>`).join("")}</select>`;
        t.querySelector("select").addEventListener("change", (e) => assign(+t.dataset.index, e.target.value));
      } else {
        t.draggable = true;
        t.dataset.slug = slug;
        t.tabIndex = 0;
        t.innerHTML = `<img alt="" data-slug="${slug}">
          <div class="ov"><span class="dot online"></span><span class="nm"></span><span class="rec"><span class="dot rec"></span>Recording</span></div>
          <div class="offline"><svg class="icon lg"><use href="#i-cctv"/></svg>No picture from this camera</div>
          <div class="tools">
            <a href="/camera/${slug}" title="Camera page" aria-label="Camera page"><svg class="icon sm"><use href="#i-eye"/></svg></a>
            <a href="/api/camera/${slug}/snapshot.jpg?download=1" title="Save a picture" aria-label="Save a picture"><svg class="icon sm"><use href="#i-camera-shot"/></svg></a>
            <button type="button" data-solo title="Fill the wall (double-click)" aria-label="Fill the wall"><svg class="icon sm"><use href="#i-expand"/></svg></button>
          </div>`;
        t.querySelector(".nm").textContent = names[slug];
        if (state.solo === slug) t.classList.add("solo");
        const img = t.querySelector("img");
        if (useStream || state.solo === slug) stream(img, D.refresh); else poll(img, D.refresh);
        t.addEventListener("dblclick", () => toggleSolo(slug));
        t.querySelector("[data-solo]").addEventListener("click", () => toggleSolo(slug));
      }
      dnd(t);
      wall.appendChild(t);
    });
    // toolbar state
    for (const b of document.querySelectorAll("[data-layout]")) b.classList.toggle("on", +b.dataset.layout === n);
    const pager = document.querySelector("[data-pager]");
    pager.hidden = pages < 2;
    document.querySelector("[data-page-label]").textContent = `${state.page + 1} of ${pages}`;
    document.querySelector("[data-fill]").checked = state.fill;
    paintStatus(lastStatus);
  }

  function escapeHtml(s) { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; }

  function assign(index, slug) {
    const from = state.order.indexOf(slug);
    while (state.order.length <= index) state.order.push(null);
    if (from >= 0) state.order[from] = state.order[index];
    state.order[index] = slug;
    state.order = normalise(state.order);
    persist(); render();
  }

  function toggleSolo(slug) { state.solo = state.solo === slug ? null : slug; render(); }

  let dragFrom = null;
  function dnd(t) {
    t.addEventListener("dragstart", (e) => { dragFrom = +t.dataset.index; t.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
    t.addEventListener("dragend", () => t.classList.remove("dragging"));
    t.addEventListener("dragover", (e) => { if (dragFrom !== null) { e.preventDefault(); t.classList.add("dropzone"); } });
    t.addEventListener("dragleave", () => t.classList.remove("dropzone"));
    t.addEventListener("drop", (e) => {
      e.preventDefault(); t.classList.remove("dropzone");
      const to = +t.dataset.index;
      if (dragFrom === null || dragFrom === to) return;
      while (state.order.length <= Math.max(to, dragFrom)) state.order.push(null);
      [state.order[dragFrom], state.order[to]] = [state.order[to], state.order[dragFrom]];
      dragFrom = null;
      state.order = normalise(state.order);
      persist(); render();
    });
  }

  // recording / connection badges, updated by app.js every few seconds
  let lastStatus = {};
  function paintStatus(st) {
    lastStatus = st || {};
    for (const t of wall.querySelectorAll(".tile[data-slug]")) {
      const s = lastStatus[t.dataset.slug];
      if (!s) continue;
      t.classList.toggle("recording", !!s.recording);
      const dot = t.querySelector(".ov .dot");
      dot.className = `dot ${s.status}`;
    }
  }
  document.addEventListener("hw:status", (e) => paintStatus(e.detail));

  // toolbar
  document.querySelectorAll("[data-layout]").forEach((b) => b.addEventListener("click", () => {
    state.layout = +b.dataset.layout; state.page = 0; state.solo = null; persist(); render();
  }));
  document.querySelectorAll("[data-page]").forEach((b) => b.addEventListener("click", () => turn(+b.dataset.page)));
  function turn(step) {
    const pages = Math.max(1, Math.ceil(state.order.length / state.layout));
    state.page = (state.page + step + pages) % pages; state.solo = null; render();
  }
  const cycleBtn = document.querySelector("[data-cycle]");
  cycleBtn.addEventListener("click", () => {
    if (state.cycle) { clearInterval(state.cycle); state.cycle = null; }
    else state.cycle = setInterval(() => turn(1), 12000);
    cycleBtn.classList.toggle("primary", !!state.cycle);
  });
  document.querySelector("[data-fill]").addEventListener("change", (e) => { state.fill = e.target.checked; persist(); render(); });

  const full = () => {
    document.body.classList.toggle("wall-full");
    const el = document.documentElement;
    if (document.body.classList.contains("wall-full")) { el.requestFullscreen && el.requestFullscreen().catch(() => {}); }
    else if (document.fullscreenElement) document.exitFullscreen();
    // Continuous video just grows with its tile; only refreshed pictures need asking for a new size.
    if (state.layout > D.maxStream) setTimeout(render, 150);
  };
  document.querySelector("[data-full]").addEventListener("click", full);
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && document.body.classList.contains("wall-full")) {
      document.body.classList.remove("wall-full");
      if (state.layout > D.maxStream) render();
    }
  });

  // saved views (stored on the server, so they're the same on every device)
  const viewSel = document.querySelector("[data-view]");
  const delBtn = document.querySelector("[data-delete-view]");
  let views = D.views || [];
  function fillViews(selectName) {
    viewSel.innerHTML = `<option value="">All cameras</option>` + views.map((v, i) => `<option value="${i}">${escapeHtml(v.name)}</option>`).join("");
    const i = views.findIndex((v) => v.name === selectName);
    viewSel.value = i >= 0 ? String(i) : "";
    delBtn.hidden = i < 0;
  }
  viewSel.addEventListener("change", () => {
    const v = views[+viewSel.value];
    delBtn.hidden = !v;
    if (v) { state.layout = LAYOUTS[v.layout] ? v.layout : 4; state.order = normalise(v.order || []); }
    else { state.order = normalise([]); }
    state.page = 0; state.solo = null; persist(); render();
  });
  async function post(url, body) {
    const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": window.hwCsrf()}, body: JSON.stringify(body)});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "Couldn't save");
    return j;
  }
  document.querySelector("[data-save-view]").addEventListener("click", async () => {
    const current = views[+viewSel.value];
    const name = prompt("Name this view (for example Outside, or Night)", current ? current.name : "");
    if (!name) return;
    try { views = (await post("/api/views", {name, layout: state.layout, order: state.order})).views; fillViews(name.trim()); }
    catch (e) { alert(e.message); }
  });
  delBtn.addEventListener("click", async () => {
    const v = views[+viewSel.value];
    if (!v || !confirm(`Delete the view "${v.name}"?`)) return;
    views = (await post("/api/views/delete", {name: v.name})).views; fillViews("");
  });

  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input,select,textarea")) return;
    const keys = {"1": 1, "2": 2, "3": 3, "4": 4, "5": 6, "6": 8, "7": 10, "8": 12, "9": 14, "0": 16};
    if (keys[e.key]) { state.layout = keys[e.key]; state.page = 0; state.solo = null; persist(); render(); }
    else if (e.key === "f" || e.key === "F") full();
    else if (e.key === "ArrowRight") turn(1);
    else if (e.key === "ArrowLeft") turn(-1);
    else if (e.key === "Escape" && state.solo) toggleSolo(state.solo);
  });
  let rz;
  window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { if (state.layout > D.maxStream) render(); }, 400); });

  render();
})();
