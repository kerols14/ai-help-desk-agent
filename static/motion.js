// Small entrance motion for dashboard pages: numbers count up, bars grow. Skipped if the user prefers less motion.
(() => {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  document.querySelectorAll(".kpi .value").forEach((el) => {
    const m = el.textContent.trim().match(/^(\d+(?:\.\d+)?)(.*)$/);
    if (!m) return;
    const target = parseFloat(m[1]), decimals = (m[1].split(".")[1] || "").length, suffix = m[2];
    const start = performance.now(), ms = 700;
    const tick = (now) => {
      const p = Math.min(1, (now - start) / ms), eased = 1 - Math.pow(1 - p, 3);
      el.textContent = (target * eased).toFixed(decimals) + suffix;
      if (p < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  document.body.classList.add("animate-in");
})();
