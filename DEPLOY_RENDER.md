# Deploy on Render (Option C — full app)

This runs the **FastAPI UI + crawler + Playwright + ZIP downloads** in one Docker web service.

## Before you start

- A **GitHub** (or GitLab / Bitbucket) account
- This folder pushed to a remote repository
- A [Render](https://render.com) account (free tier works for testing)

**Free tier notes:**

- Service **sleeps after ~15 minutes** with no traffic; the first visit after sleep can take 30–60+ seconds.
- **512 MB RAM** — large crawls may be slow or run out of memory; start with smaller sites or use **Static only** in the UI.
- **Ephemeral disk** — job files are lost on redeploy/restart (fine for one-off downloads).
- First Docker build installs Chromium (~5–10 min).

---

## Step 1 — Push code to GitHub

In PowerShell (from your project folder):

```powershell
cd c:\Users\madha\Desktop\Scripts

git init
git add .
git commit -m "Site image downloader — Render deploy"

# Create a new empty repo on GitHub, then:
git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
git branch -M main
git push -u origin main
```

Skip `git init` if the repo already exists; only add, commit, and push new changes.

---

## Step 2 — Create the service on Render

### A) Blueprint (recommended — uses `render.yaml`)

1. Open [https://dashboard.render.com/](https://dashboard.render.com/)
2. **New +** → **Blueprint**
3. Connect your GitHub account and select **YOUR_REPO**
4. Render reads `render.yaml` and creates **site-image-downloader**
5. Click **Apply** / **Create**

### B) Manual Docker web service

1. **New +** → **Web Service**
2. Connect the same repo
3. Settings:
   - **Runtime:** Docker
   - **Dockerfile path:** `./Dockerfile`
   - **Plan:** Free
   - **Health check path:** `/`
4. Environment variables (optional; Dockerfile already sets output dir):

   | Key | Value |
   |-----|--------|
   | `PYTHONUNBUFFERED` | `1` |
   | `DOWNLOAD_OUTPUT_DIR` | `/data/outputs` |

5. **Create Web Service**

---

## Step 3 — Wait for the build

- **Logs** tab: `pip install` → `playwright install chromium` → `uvicorn` starting
- Build success looks like: `Listening on http://0.0.0.0:XXXX` (Render sets `PORT` automatically)
- Open the URL Render shows, e.g. `https://site-image-downloader.onrender.com`

---

## Step 4 — Smoke test

1. **Home:** `https://YOUR-SERVICE.onrender.com/` — landing page
2. **App:** `https://YOUR-SERVICE.onrender.com/app` — downloader
3. Run a **small** site first (e.g. `https://example.com`) with default settings
4. When status is **complete**, use **Download ZIP**

If the service was sleeping, the first request may time out in the browser — refresh after ~1 minute.

---

## Step 5 — Auto-deploy on push (default)

With Blueprint `autoDeploy: true`, every push to `main` triggers a new deploy.

---

## Troubleshooting

| Problem | What to do |
|--------|------------|
| Build fails on Playwright | Check build logs; ensure Dockerfile `playwright install-deps chromium` completed |
| 502 / service not starting | Confirm `CMD` uses `$PORT` (already in Dockerfile) |
| Crawl dies / OOM | Use **Static only**, fewer workers, or upgrade plan for more RAM |
| Playwright errors in logs | On free tier, memory may be tight; try static-only first |
| Very slow first load | Free tier cold start after sleep — normal |
| Job lost after redeploy | Expected; ephemeral disk and in-memory jobs reset on deploy |

---

## Local Docker test (same image as Render)

```powershell
cd c:\Users\madha\Desktop\Scripts
docker build -t site-image-downloader .
docker run --rm -p 8000:8000 -e PORT=8000 site-image-downloader
```

Open http://127.0.0.1:8000

---

## Custom domain (optional)

Render dashboard → your service → **Settings** → **Custom Domains** → add DNS records as shown.
