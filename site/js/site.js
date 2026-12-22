// Both languages are real pages (/ and /ar/). This only remembers the choice, and moves the marks on the "one second" ruler.
(() => {
  const key = "mv.lang", root = document.documentElement, here = root.lang;
  let saved = null;
  try { saved = localStorage.getItem(key); } catch { /* private window */ }

  // Addresses from before the website had its own first page: /#developer/install is now /app/#developer/install
  if (/^#(station|sales|products|shop|connect|developer)(\/|$)/.test(location.hash)) return location.replace((here === "ar" ? "../" : "") + "app/" + location.hash);

  // First visit: an Arabic browser gets the Arabic page
  if (here === "en" && (saved || (navigator.language?.startsWith("ar") ? "ar" : "en")) === "ar" && !location.pathname.includes("/try")) return location.replace("ar/" + location.search + location.hash);

  try { localStorage.setItem(key, here); } catch { /* private window */ }                          // the app opens in the language of this page

  addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-lang]").forEach(a => a.addEventListener("click", () => { try { localStorage.setItem(key, a.dataset.lang); } catch { /* same */ } }));
    const second = document.querySelector(".second");
    if (!second || !("IntersectionObserver" in window)) return;
    second.classList.add("wait");
    new IntersectionObserver((seen, watch) => { if (seen.some(s => s.isIntersecting)) { second.classList.replace("wait", "run"); watch.disconnect(); } }, { threshold: .35 }).observe(second.querySelector("ol"));
  });
})();
