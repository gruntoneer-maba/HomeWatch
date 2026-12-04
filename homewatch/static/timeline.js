// Timeline: one row per camera across a day, events coloured by what was seen.
(() => {
  const root = document.querySelector("[data-tl]");
  if (!root) return;
  const store = window.hwStore || {get() {}, set() {}};
  const state = {
    hours: +(store.get("hw-tl-hours") || (window.innerWidth < 700 ? 6 : 24)), cat: "all", data: null, selected: null, list: [],
  };
  const fmtLen = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round(s % 3600 / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.max(1, Math.round(s))} s`;
  const esc = (s) => { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; };
  const title = (ev) => ev.people.length ? ev.people.join(", ") : ev.unknown_faces ? "Unknown person"
    : ev.labels.length ? ev.labels[0][0].toUpperCase() + ev.labels[0].slice(1) + (ev.labels.length > 1 ? ` and ${ev.labels.slice(1).join(", ")}` : "") : "Activity";
  const visible = (ev) => state.cat === "all" ? true : state.cat === "unknown" ? ev.unknown_faces > 0
    : state.cat === "starred" ? ev.starred : ev.category === state.cat;

  async function load(keepScroll) {
    const r = await fetch(`/api/timeline?date=${root.dataset.date}`);
    if (!r.ok) { root.innerHTML = `<div class="tl-empty">Couldn't load the timeline. Reload the page to try again.</div>`; return; }
    state.data = await r.json();
    render(keepScroll);
  }

  function render(keepScroll) {
    const D = state.data;
    const span = D.day_end - D.day_start;
    const oldScroll = root.querySelector(".tl-scroll");
    const prevLeft = oldScroll ? oldScroll.scrollLeft / Math.max(1, oldScroll.scrollWidth) : null;
    const evs = D.events.filter(visible);
    state.list = evs.slice().sort((a, b) => a.start - b.start);
    document.querySelector("[data-summary]").textContent =
      `${evs.length} event${evs.length === 1 ? "" : "s"}${state.cat === "all" ? "" : " shown"} on this day`;
    if (!D.cameras.length) {
      root.innerHTML = `<div class="tl-empty">No cameras yet. <a href="/cameras/find">Add a camera</a> and its events appear here.</div>`;
      return;
    }
    const hoursInDay = Math.round(span / 3600);
    const names = D.cameras.map((c) => `<div title="${esc(c)}">${esc(c)}</div>`).join("");
    // label spacing: at least ~56 px between hour labels, whatever the screen width
    const nameW = window.innerWidth <= 900 ? 110 : 170;
    const trackW = Math.max(200, (root.clientWidth - nameW) * (24 / state.hours));
    const pxPerHour = trackW / hoursInDay;
    const step = [1 / 6, 0.25, 0.5, 1, 2, 3, 6].find((k) => k * pxPerHour >= 56) || 6;
    let ruler = "", lines = "";
    for (let h = 0; h <= hoursInDay + 1e-9; h += step) {
      const pct = (h / hoursInDay) * 100;
      const hh = Math.floor(h), mm = Math.round((h - hh) * 60);
      if (h > 0 && h < hoursInDay) ruler += `<span style="left:${pct}%">${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}</span>`;
      lines += `<i class="tl-hour" style="left:${pct}%"></i>`;
    }
    const rows = D.cameras.map((cam) => {
      const blocks = evs.filter((e) => e.camera === cam).map((e) => {
        const s = Math.max(e.start, D.day_start), en = Math.min(e.end || Math.min(D.now, e.start + 60), D.day_end);
        const left = (s - D.day_start) / span * 100, width = Math.max(0, (en - s) / span * 100);
        const cls = `${e.category}${e.unknown_faces ? " unknown" : ""}${e.starred ? " starred" : ""}${state.selected === e.id ? " on" : ""}`;
        return `<button type="button" class="tl-ev ${cls}" data-id="${e.id}" style="left:${left}%;width:${width}%" aria-label="${esc(title(e))} at ${esc(e.time)}"></button>`;
      }).join("");
      return `<div class="tl-row">${lines}${blocks}</div>`;
    }).join("");
    const nowLine = D.now >= D.day_start && D.now < D.day_end ? `<i class="tl-now" style="left:${(D.now - D.day_start) / span * 100}%"></i>` : "";
    const width = Math.round(24 / state.hours * 100);
    root.innerHTML = `<div class="tl-scroll"><div class="tl-grid" style="width:calc(${nameW}px + (100% - ${nameW}px) * ${width / 100})">
        <div class="tl-names"><div class="ruler-cell">${new Date(D.day_start * 1000).toLocaleDateString(undefined, nameW < 170 ? {weekday: "short", day: "numeric", month: "short"} : {weekday: "long", day: "numeric", month: "long"})}</div>${names}</div>
        <div class="tl-tracks"><div class="tl-ruler">${ruler}</div>${rows}${nowLine}</div>
      </div></div>${evs.length ? "" : `<div class="tl-empty" style="padding:18px">Nothing ${state.cat === "all" ? "recorded" : "of this kind"} on this day.</div>`}`;
    const sc = root.querySelector(".tl-scroll");
    if (keepScroll && prevLeft !== null) sc.scrollLeft = prevLeft * sc.scrollWidth;
    else if (state.hours < 24) {
      const focus = state.selected ? D.events.find((e) => e.id === state.selected) : null;
      const t = focus ? focus.start : (D.now < D.day_end ? D.now : (evs[0] || {}).start || D.day_start);
      sc.scrollLeft = (t - D.day_start) / span * (sc.scrollWidth - nameW) - (sc.clientWidth - nameW) / 2;
    }
    wire(sc);
    for (const b of document.querySelectorAll("[data-hours]")) b.classList.toggle("on", +b.dataset.hours === state.hours);
  }

  // hover preview, click to play, drag to pan
  let tip, rzT;
  window.addEventListener("resize", () => { clearTimeout(rzT); rzT = setTimeout(() => state.data && render(true), 300); });
  function wire(sc) {
    sc.addEventListener("click", (e) => {
      const b = e.target.closest(".tl-ev");
      if (b && !sc.dataset.moved) select(+b.dataset.id);
    });
    sc.addEventListener("mouseover", (e) => {
      const b = e.target.closest(".tl-ev");
      if (!b) return;
      const ev = state.data.events.find((x) => x.id === +b.dataset.id);
      tip = tip || Object.assign(document.createElement("div"), {className: "tl-tip"});
      tip.innerHTML = `${ev.snapshot ? `<img src="/media/snapshot/${ev.id}" alt="">` : ""}<div><b>${esc(title(ev))}</b><br><span class="muted">${esc(ev.camera)}, ${esc(ev.time)}</span></div>`;
      document.body.appendChild(tip);
      const r = b.getBoundingClientRect();
      tip.style.left = `${Math.min(window.innerWidth - 270, Math.max(10, r.left))}px`;
      tip.style.top = `${r.top > 260 ? r.top - (ev.snapshot ? 210 : 70) : r.bottom + 8}px`;
    });
    sc.addEventListener("mouseout", (e) => { if (e.target.closest(".tl-ev") && tip) tip.remove(); });
    let startX = null, startLeft = 0;
    sc.addEventListener("pointerdown", (e) => { if (e.button) return; startX = e.clientX; startLeft = sc.scrollLeft; delete sc.dataset.moved; });
    window.addEventListener("pointermove", (e) => {
      if (startX === null) return;
      const dx = e.clientX - startX;
      if (Math.abs(dx) > 4) { sc.dataset.moved = "1"; sc.classList.add("dragging"); }
      sc.scrollLeft = startLeft - dx;
    });
    window.addEventListener("pointerup", () => { startX = null; sc.classList.remove("dragging"); setTimeout(() => delete sc.dataset.moved, 0); });
  }

  const player = document.querySelector("[data-player]");
  function select(id) {
    const ev = state.data.events.find((e) => e.id === id);
    if (!ev) return;
    state.selected = id;
    player.hidden = false;
    const media = player.querySelector("[data-media]");
    media.innerHTML = ev.clip
      ? `<video controls autoplay muted playsinline preload="metadata" ${ev.snapshot ? `poster="/media/snapshot/${ev.id}"` : ""} src="/media/clip/${ev.id}"></video>`
      : ev.snapshot ? `<img class="ph" style="object-fit:contain;padding:0" src="/media/snapshot/${ev.id}" alt="">` : `<div class="ph">This event has no recording.</div>`;
    player.querySelector("[data-p-title]").textContent = title(ev);
    player.querySelector("[data-p-camera]").textContent = ev.camera;
    player.querySelector("[data-p-time]").textContent = ev.time;
    player.querySelector("[data-p-len]").textContent = ev.end ? fmtLen(ev.end - ev.start) : "Still recording";
    player.querySelector("[data-p-tags]").innerHTML =
      ev.people.map((p) => `<span class="tag known">${esc(p)}</span>`).join("") +
      (ev.unknown_faces ? `<span class="tag unknown">${ev.unknown_faces} unknown</span>` : "") +
      ev.labels.map((l) => `<span class="tag">${esc(l)}</span>`).join("");
    player.querySelector("[data-p-open]").href = `/events/${ev.id}`;
    const dl = player.querySelector("[data-p-download]");
    dl.hidden = !ev.clip; dl.href = `/media/clip/${ev.id}?download=1`;
    paintStar(ev);
    for (const b of root.querySelectorAll(".tl-ev.on")) b.classList.remove("on");
    const b = root.querySelector(`.tl-ev[data-id="${id}"]`);
    if (b) { b.classList.add("on"); b.scrollIntoView({block: "nearest", inline: "center", behavior: "smooth"}); }
    player.scrollIntoView({block: "nearest", behavior: "smooth"});
  }
  function paintStar(ev) {
    const s = player.querySelector("[data-p-star]");
    s.querySelector("span").textContent = ev.starred ? "Starred" : "Star";
    s.classList.toggle("primary", ev.starred);
  }
  player.querySelector("[data-p-star]").addEventListener("click", async () => {
    const ev = state.data.events.find((e) => e.id === state.selected);
    if (!ev) return;
    const r = await fetch(`/events/${ev.id}/star`, {method: "POST", headers: {"X-CSRF-Token": window.hwCsrf(), Accept: "application/json"}});
    if (r.ok) { ev.starred = (await r.json()).starred; paintStar(ev); render(true); }
  });
  const step = (dir) => {
    if (!state.list.length) return;
    const i = state.list.findIndex((e) => e.id === state.selected);
    const next = i < 0 ? (dir > 0 ? 0 : state.list.length - 1) : Math.min(state.list.length - 1, Math.max(0, i + dir));
    select(state.list[next].id);
  };
  document.querySelectorAll("[data-step]").forEach((b) => b.addEventListener("click", () => step(+b.dataset.step)));
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input,select,textarea")) return;
    if (e.key === "ArrowRight") step(1); else if (e.key === "ArrowLeft") step(-1);
  });
  document.querySelectorAll("[data-hours]").forEach((b) => b.addEventListener("click", () => {
    state.hours = +b.dataset.hours; store.set("hw-tl-hours", state.hours); render(false);
  }));
  document.querySelectorAll("[data-cat]").forEach((b) => b.addEventListener("click", () => {
    state.cat = b.dataset.cat;
    document.querySelectorAll("[data-cat]").forEach((x) => x.classList.toggle("on", x === b));
    render(true);
  }));

  load(false);
  if (root.dataset.today === "1") setInterval(() => { if (!document.hidden) load(true); }, 30000);
})();
