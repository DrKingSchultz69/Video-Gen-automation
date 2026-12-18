# Shorts Pipeline

Local dashboard for researching AI and tech stories, preparing a short video, and approving its exact final package before any platform publishing.

## Run locally

Requires Python 3.11+ and FFmpeg (`ffmpeg` and `ffprobe` on `PATH`).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. The source sync runs at startup and every 60 minutes. Set `SYNC_INTERVAL_MINUTES=0` in the shell to disable it. The app reads process environment variables; it does not load `.env` automatically. See [.env.example](.env.example) for available settings.

```powershell
# Optional AI drafting in this PowerShell session
$env:OPENAI_API_KEY = "your-key"
$env:OPENAI_MODEL = "gpt-4.1-mini"
```

AI drafting uses an OpenAI-compatible `/chat/completions` endpoint. `OPENAI_BASE_URL` defaults to `https://api.openai.com/v1`. It sends a headline and source URL to the configured provider. It does **not** read or verify the article, so review every suggested claim and demo step.

## Current workflow

1. **Sync sources** or add a URL. The app reads configured RSS feeds, GitHub Releases, and Hacker News API, then deduplicates URLs in SQLite.
2. Review claims against primary sources and write the script. An AI draft is optional.
3. Upload your own demo recording of 52 seconds or less. Render the hook, demo, and ending into a vertical MP4 with FFmpeg. Narration and timed captions are not automated yet.
4. Watch the MP4, check the claims and links, and complete Instagram, YouTube, and Facebook text packages. Approve the final package. Edits clear approval; script edits also require a fresh render.

**Publishing is disabled.** The publish endpoint returns HTTP 501 after approval; no social account is connected. Comments, analytics, automatic demo capture, and automatic verification are still to build. See [architecture and status](docs/ARCHITECTURE.md).

## Test

```powershell
python -m unittest discover -s tests -v
```

GitHub Actions runs the same test on pushes and pull requests.

## Push to GitHub

The app stores its database and rendered media under `data/`. Git ignores that directory, `.env`, virtual environments, and Python caches. **Your local stories and videos will not appear in the repo.** Back up `data/` separately if you need to move them to another machine. Do not commit account tokens, OAuth credentials, or API keys.

From this folder, after creating an empty GitHub repository:

```powershell
git status --short
git add .
git status --short
git commit -m "Add local shorts pipeline and dashboard"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPO.git
git push -u origin main
```

Replace the remote URL with your repository URL. If you already configured `origin`, use `git remote set-url origin <your-repo-url>` instead of `git remote add`. Check the staged file list before committing; it should contain source, docs, tests, and workflow files, with no `data/` or secrets.

This app has no login. Keep it bound to `127.0.0.1`; a GitHub repository is for source code, not a safe way to host this dashboard publicly.
