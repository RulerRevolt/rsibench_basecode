/**
 * Scroll-reveal for any element carrying `data-reveal`. Content stays fully visible
 * without JS, under prefers-reduced-motion, and with `?static` (used for screenshots).
 * State lives in `data-in` rather than className so React re-renders never reset it.
 */
export function startReveal(): void {
  const params = new URLSearchParams(window.location.search);
  // `?static` freezes every animation at its final frame (used for screenshots).
  if (params.has("static")) document.documentElement.classList.add("no-motion");
  if (
    params.has("static") ||
    !("IntersectionObserver" in window) ||
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  )
    return;

  document.documentElement.classList.add("reveal-on");
  const io = new IntersectionObserver(
    (entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        e.target.setAttribute("data-in", "");
        io.unobserve(e.target);
      }
    },
    { rootMargin: "0px 0px -6% 0px", threshold: 0.06 },
  );
  const scan = () => {
    document.querySelectorAll("[data-reveal]:not([data-in]):not([data-watch])").forEach((el) => {
      el.setAttribute("data-watch", "");
      io.observe(el);
    });
  };
  scan();
  new MutationObserver(scan).observe(document.body, { childList: true, subtree: true });
}
