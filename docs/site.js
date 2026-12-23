// Point the download buttons straight at the newest .deb. Without this they
// still lead to the latest release page.
fetch("https://api.github.com/repos/xfrends/magic-mouse-driver/releases/latest")
  .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
  .then((release) => {
    const deb = release.assets.find((a) => a.name.endsWith(".deb"));
    if (!deb) return;
    for (const link of document.querySelectorAll("[data-deb]")) {
      link.href = deb.browser_download_url;
      // The page stays open during the download: show what to do next.
      link.addEventListener("click", () => setTimeout(() => { location.hash = "install"; }, 400));
    }
    for (const el of document.querySelectorAll("[data-release]")) {
      el.textContent = ` · ${release.tag_name} · ${Math.ceil(deb.size / 1024)} KB`;
    }
  })
  .catch(() => {});

for (const button of document.querySelectorAll(".copy")) {
  const label = button.textContent;
  button.addEventListener("click", async () => {
    const pre = button.previousElementSibling;
    try {
      await navigator.clipboard.writeText(pre.textContent);
      button.textContent = button.dataset.done;
      setTimeout(() => { button.textContent = label; }, 1600);
    } catch {
      getSelection().selectAllChildren(pre);   // no clipboard access: ready for Ctrl+C
    }
  });
}
