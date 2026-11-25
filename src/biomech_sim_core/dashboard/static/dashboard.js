// Client-side helpers for the biomech_sim dashboard (ADR-0014). Plain DOM code hooked
// to CSS classes: trame templates cannot reach `window`, so nothing here is called
// from a template, and trame's widgets drop unknown (data-*) attributes, so the
// parameters are class names too.
//
// * .bms-splitter.bms-width-<state var>: drag to resize a panel. The width lives in
//   a client-only trame state variable (no server round trip) and in localStorage.
// * .bms-scroll inside .bms-hint: shows "more this way" edges when content is cut off
//   horizontally (.bms-more-left / .bms-more-right on the .bms-hint wrapper); clicking
//   an edge scrolls that way.
// * .bms-zoom: a pan/zoom view of the SVG inside it (the pipeline graph). Fits the
//   viewport by default; wheel zooms around the cursor, drag pans, and
//   .bms-zoom-btn.bms-zoom-{fit,in,out,actual} buttons in the same .bms-zoom-frame act on it. A
//   drag does not count as a click on a stage.
(() => {
  const LIMITS = { drawer_width: [220, 900], detail_width: [260, 1400] };

  function trameState() {
    return window.trame && window.trame.state;
  }

  // -- restore saved widths once trame is up ---------------------------------------
  const restore = setInterval(() => {
    const state = trameState();
    if (!state) return;
    clearInterval(restore);
    for (const key of Object.keys(LIMITS)) {
      const saved = Number(localStorage.getItem(`bms.${key}`));
      if (saved) state.set(key, saved);
    }
  }, 200);

  // -- splitters ---------------------------------------------------------------------
  document.addEventListener("mousedown", (e) => {
    const handle = e.target.closest && e.target.closest(".bms-splitter");
    const state = trameState();
    if (!handle || !state || e.button !== 0) return;
    e.preventDefault();
    const key = [...handle.classList].find((c) => c.startsWith("bms-width-")).slice("bms-width-".length);
    const [lo, hi] = LIMITS[key] || [200, 2000];
    const start = e.clientX;
    const width0 = Number(state.get(key)) || 400;
    let frame = 0;
    let width = width0;
    document.body.classList.add("bms-resizing");
    const move = (ev) => {
      width = Math.max(lo, Math.min(hi, width0 + ev.clientX - start, window.innerWidth - 200));
      if (!frame) {
        frame = requestAnimationFrame(() => {
          frame = 0;
          state.set(key, Math.round(width));
        });
      }
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      document.body.classList.remove("bms-resizing");
      localStorage.setItem(`bms.${key}`, String(Math.round(width)));
      window.dispatchEvent(new Event("resize")); // let the 3-D views refit
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  });

  // -- cut-off hints -----------------------------------------------------------------
  function updateHints() {
    for (const scroller of document.querySelectorAll(".bms-scroll")) {
      const wrap = scroller.closest(".bms-hint");
      if (!wrap) continue;
      const hidden = scroller.scrollWidth - scroller.clientWidth;
      wrap.classList.toggle("bms-more-left", hidden > 1 && scroller.scrollLeft > 1);
      wrap.classList.toggle("bms-more-right", hidden > 1 && scroller.scrollLeft < hidden - 1);
    }
  }
  setInterval(updateHints, 400);
  document.addEventListener("scroll", updateHints, true);
  window.addEventListener("resize", updateHints);
  document.addEventListener("click", (e) => {
    const wrap = e.target.closest && e.target.closest(".bms-hint");
    if (!wrap || !e.target.classList.contains("bms-edge")) return;
    const scroller = wrap.querySelector(".bms-scroll");
    const dir = e.target.classList.contains("bms-edge-left") ? -1 : 1;
    scroller.scrollBy({ left: dir * scroller.clientWidth * 0.8, behavior: "smooth" });
  });

  // -- pan / zoom of an SVG ------------------------------------------------------------
  // The SVG's original viewBox (its full drawing) is kept in data-fit; zooming and
  // panning change the viewBox, and "actual" shows it at 1 SVG unit = 1 pixel.
  function svgOf(el) {
    const frame = el.closest(".bms-zoom-frame");
    return frame && frame.querySelector(".bms-zoom svg");
  }
  function box(svg) {
    if (!svg.dataset.fit) svg.dataset.fit = svg.getAttribute("viewBox");
    const vb = (svg.getAttribute("viewBox") || svg.dataset.fit).split(/[ ,]+/).map(Number);
    return { x: vb[0], y: vb[1], w: vb[2], h: vb[3] };
  }
  function setBox(svg, b) {
    svg.setAttribute("viewBox", `${b.x} ${b.y} ${b.w} ${b.h}`);
  }
  function zoomAt(svg, factor, cx, cy) {
    // keep the point under (cx, cy) in client pixels fixed
    const b = box(svg);
    const r = svg.getBoundingClientRect();
    const fit = svg.dataset.fit.split(/[ ,]+/).map(Number);
    const scale = Math.min(r.width / b.w, r.height / b.h);
    const ox = (r.width - b.w * scale) / 2, oy = 0; // preserveAspectRatio xMidYMin
    const px = b.x + (cx - r.left - ox) / scale;
    const py = b.y + (cy - r.top - oy) / scale;
    const w = Math.max(fit[2] / 20, Math.min(fit[2] * 4, b.w / factor));
    const f = b.w / w;
    const h = b.h / f;
    setBox(svg, { x: px - (px - b.x) / f, y: py - (py - b.y) / f, w, h });
  }
  document.addEventListener(
    "wheel",
    (e) => {
      const zoom = e.target.closest && e.target.closest(".bms-zoom");
      const svg = zoom && zoom.querySelector("svg");
      if (!svg) return;
      e.preventDefault();
      zoomAt(svg, Math.exp(-e.deltaY * 0.0015), e.clientX, e.clientY);
    },
    { passive: false },
  );
  document.addEventListener("mousedown", (e) => {
    const zoom = e.target.closest && e.target.closest(".bms-zoom");
    const svg = zoom && zoom.querySelector("svg");
    if (!svg || e.button !== 0) return;
    const b0 = box(svg);
    const r = svg.getBoundingClientRect();
    const scale = Math.min(r.width / b0.w, r.height / b0.h);
    const x0 = e.clientX, y0 = e.clientY;
    let moved = false;
    const move = (ev) => {
      const dx = ev.clientX - x0, dy = ev.clientY - y0;
      if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
      if (moved) {
        zoom.classList.add("bms-panning");
        setBox(svg, { ...b0, x: b0.x - dx / scale, y: b0.y - dy / scale });
      }
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      zoom.classList.remove("bms-panning");
      if (moved) {
        // swallow the click that follows a drag, so it does not open a stage
        const swallow = (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
        };
        window.addEventListener("click", swallow, { capture: true, once: true });
        setTimeout(() => window.removeEventListener("click", swallow, { capture: true }), 50);
      }
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  });
  document.addEventListener("click", (e) => {
    const button = e.target.closest && e.target.closest(".bms-zoom-btn");
    const svg = button && svgOf(button);
    if (!svg) return;
    const r = svg.getBoundingClientRect();
    const fit = (svg.dataset.fit || svg.getAttribute("viewBox")).split(/[ ,]+/).map(Number);
    svg.dataset.fit = fit.join(" ");
    const action = [...button.classList].find((c) => /^bms-zoom-(fit|in|out|actual)$/.test(c)).slice("bms-zoom-".length);
    if (action === "fit") setBox(svg, { x: fit[0], y: fit[1], w: fit[2], h: fit[3] });
    if (action === "in") zoomAt(svg, 1.25, r.left + r.width / 2, r.top + r.height / 2);
    if (action === "out") zoomAt(svg, 0.8, r.left + r.width / 2, r.top + r.height / 2);
    if (action === "actual") {
      // 1 SVG unit = 1 screen pixel, top left of the drawing
      setBox(svg, { x: fit[0], y: fit[1], w: r.width, h: r.height });
    }
  });
})();
