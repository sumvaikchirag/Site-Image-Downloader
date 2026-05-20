(function () {
  const $ = (id) => document.getElementById(id);
  const urlEl = $("url");
  const urlLabel = $("urlLabel");
  const scopeHint = $("scopeHint");
  const scopeSite = $("scopeSite");
  const scopePage = $("scopePage");
  const logEl = $("log");
  const statusEl = $("statusLine");
  const btn = $("start");
  const dl = $("download");
  const workers = $("workers");
  const workersVal = $("workersVal");

  const SCOPE = {
    site: {
      single_page: false,
      label: "Website URL",
      placeholder: "https://example.com",
      hint: "Crawl every page on the domain and collect all images.",
    },
    page: {
      single_page: true,
      label: "Page URL",
      placeholder: "https://example.com/gallery/item-42",
      hint: "Scroll only this page (Playwright) and download images found here — no other pages.",
    },
  };

  let activeScope = "site";

  function setScope(scope) {
    if (!SCOPE[scope] || scope === activeScope) return;
    activeScope = scope;
    const cfg = SCOPE[scope];
    scopeSite.classList.toggle("active", scope === "site");
    scopePage.classList.toggle("active", scope === "page");
    scopeSite.setAttribute("aria-selected", scope === "site" ? "true" : "false");
    scopePage.setAttribute("aria-selected", scope === "page" ? "true" : "false");
    urlLabel.textContent = cfg.label;
    urlEl.placeholder = cfg.placeholder;
    scopeHint.textContent = cfg.hint;
  }

  scopeSite.addEventListener("click", () => setScope("site"));
  scopePage.addEventListener("click", () => setScope("page"));

  workers.addEventListener("input", () => {
    workersVal.textContent = workers.value;
  });

  let pollTimer = null;
  let currentJob = null;

  function setStatus(text, cls) {
    statusEl.className = "status-line" + (cls ? " " + cls : "");
    statusEl.innerHTML = text;
  }

  async function poll() {
    if (!currentJob) return;
    const r = await fetch("/api/jobs/" + currentJob);
    if (!r.ok) return;
    const data = await r.json();
    logEl.textContent = data.logs.join("\n");
    logEl.scrollTop = logEl.scrollHeight;

    if (data.status === "queued" || data.status === "running") {
      setStatus("Status: <strong>" + data.status + "</strong>", "");
      btn.disabled = true;
    } else if (data.status === "complete") {
      setStatus("Status: <strong>complete</strong>", "done");
      btn.disabled = false;
      if (pollTimer) clearInterval(pollTimer);
      if (data.zip_ready) {
        dl.href = "/api/jobs/" + currentJob + "/download";
        dl.style.display = "inline-flex";
      }
    } else if (data.status === "error") {
      setStatus("Status: <strong>error</strong> — " + (data.error || "unknown"), "err");
      btn.disabled = false;
      if (pollTimer) clearInterval(pollTimer);
    }
  }

  btn.addEventListener("click", async () => {
    dl.style.display = "none";
    const u = urlEl.value.trim();
    if (!u) {
      setStatus("Enter a URL.", "err");
      return;
    }
    btn.disabled = true;
    logEl.textContent = "";
    setStatus("Starting…", "");

    const r = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: u,
        static_only: $("staticOnly").checked,
        single_page: SCOPE[activeScope].single_page,
        workers: parseInt(workers.value, 10),
      }),
    });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      setStatus("Failed to start: " + (err.detail || r.status), "err");
      btn.disabled = false;
      return;
    }
    const { job_id } = await r.json();
    currentJob = job_id;
    setStatus("Job <strong>" + job_id + "</strong> — running…", "");
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(poll, 800);
    poll();
  });

  const params = new URLSearchParams(window.location.search);
  const prefill = params.get("url");
  if (prefill) urlEl.value = prefill;
  const mode = params.get("mode");
  if (mode === "page" || params.get("single_page") === "1") {
    setScope("page");
  }
})();
