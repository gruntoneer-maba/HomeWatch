// Live pictures. Tiles marked data-live="stream" use continuous MJPEG video; if the server has
// no free live slot (or the stream drops) they fall back to a picture refreshed every second.
// Tiles marked data-live="poll" always refresh a picture, which costs the server nothing between requests.
(() => {
  const INTERVAL = 1000;

  function poll(img) {
    if (img.dataset.polling) return;
    img.dataset.polling = "1";
    const slug = img.dataset.slug;
    const next = (delay) => setTimeout(tick, delay);
    function tick() {
      if (document.hidden) return next(INTERVAL);        // don't fetch for a hidden tab
      const probe = new Image();
      probe.onload = () => { img.src = probe.src; img.classList.remove("waiting"); next(INTERVAL); };
      probe.onerror = () => { img.classList.add("waiting"); next(INTERVAL * 3); };
      probe.src = `/live/${encodeURIComponent(slug)}.jpg?t=${Date.now()}`;
    }
    tick();
  }

  for (const img of document.querySelectorAll("img[data-live]")) {
    if (img.dataset.live === "stream") {
      img.addEventListener("error", () => {
        const note = img.parentElement.querySelector(".livenote");
        if (note) note.hidden = false;
        poll(img);
      }, {once: true});
      img.src = `/stream/${encodeURIComponent(img.dataset.slug)}`;
    } else {
      poll(img);
    }
  }
})();
