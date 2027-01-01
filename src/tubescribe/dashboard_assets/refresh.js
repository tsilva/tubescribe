(() => {
  const initial = document.currentScript.dataset.revision;
  let checking = false;
  let timer;

  async function check() {
    clearTimeout(timer);
    if (checking || document.hidden) return;
    if (document.activeElement?.matches("input,select")) {
      timer = setTimeout(check, 2500);
      return;
    }
    checking = true;
    try {
      const response = await fetch("/revision", {cache: "no-store", signal: AbortSignal.timeout(3000)});
      if (!response.ok) return;
      const version = await response.text();
      if (/^[0-9a-f]{32}$/.test(version) && version !== initial) location.reload();
    } catch {
      // The service may be restarting. Retry on the next visible tick.
    } finally {
      checking = false;
      if (!document.hidden) timer = setTimeout(check, 2500);
    }
  }

  window.addEventListener("pageshow", check);
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pagehide", () => clearTimeout(timer));
})();
