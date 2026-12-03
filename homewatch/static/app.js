// Shared behaviour for every signed-in page: menu, clock, theme, and pop-up alerts for new events.
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
  };
  window.hwStore = store;
  window.hwCsrf = () => (document.querySelector('input[name="csrf"]') || {}).value || "";

  // mobile menu
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-menu]")) document.body.classList.toggle("nav-open");
    else if (document.body.classList.contains("nav-open") && !e.target.closest(".rail")) document.body.classList.remove("nav-open");
  });

  // theme
  const root = document.documentElement;
  const themeBtn = $("[data-theme-toggle]");
  const paintIcon = () => themeBtn && $("use", themeBtn).setAttribute("href", root.dataset.theme === "light" ? "#i-moon" : "#i-sun");
  paintIcon();
  themeBtn && themeBtn.addEventListener("click", () => {
    root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    store.set("hw-theme", root.dataset.theme);
    paintIcon();
  });

  // clock
  const clock = $("[data-clock]");
  if (clock) {
    const h24 = clock.dataset["24h"] === "1";
    const tick = () => { clock.textContent = new Date().toLocaleString(undefined, {weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: !h24}); };
    tick(); setInterval(tick, 15000);
  }

  // pop-up alerts for new events (any page)
  const box = $("#toasts");
  if (!box) return;
  let last = parseInt(box.dataset.last || "0", 10);
  const describe = (ev) => {
    if (ev.people && ev.people.length) return {cls: "person", title: ev.people.join(", ")};
    if (ev.unknown_faces) return {cls: "unknown", title: "Unknown person"};
    const l = ev.labels || [];
    return {cls: ev.category, title: l.length ? l[0][0].toUpperCase() + l[0].slice(1) + (l.length > 1 ? ` and ${l.length - 1} more` : "") : "Activity"};
  };
  function show(ev) {
    const d = describe(ev);
    const a = document.createElement("a");
    a.className = `toast ${d.cls}`;
    a.href = `/events/${ev.id}`;
    a.innerHTML = `<img alt=""><div><b></b><span></span></div><button type="button" aria-label="Dismiss">✕</button>`;
    if (ev.snapshot) a.querySelector("img").src = `/media/snapshot/${ev.id}`;
    a.querySelector("b").textContent = d.title;
    a.querySelector("span").textContent = `${ev.camera}, ${ev.time}`;
    a.querySelector("button").addEventListener("click", (e) => { e.preventDefault(); a.remove(); });
    box.prepend(a);
    while (box.children.length > 4) box.lastChild.remove();
    setTimeout(() => a.remove(), 12000);
  }
  async function poll() {
    if (!document.hidden) {
      try {
        const r = await fetch(`/api/activity?after=${last}`, {headers: {Accept: "application/json"}});
        if (r.ok) {
          const j = await r.json();
          for (const ev of j.events) { show(ev); last = Math.max(last, ev.id); }
          document.dispatchEvent(new CustomEvent("hw:status", {detail: j.status}));
        }
      } catch (e) { /* server restarting */ }
    }
    setTimeout(poll, 5000);
  }
  setTimeout(poll, 3000);
})();
