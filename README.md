# 🎯 GitHub Trending AI Radar

An autonomous, two-stage AI agent that discovers fast-trending GitHub repositories, verifies real engineering substance using dependency manifests and recent commits, sends structured HTML reports to Gmail, and automatically updates a live searchable web dashboard every 4 hours.

[![Live Dashboard](https://img.shields.io/badge/Live_Dashboard-Visit_Site-E63946?style=for-the-badge&logo=githubpages&logoColor=white)](https://bhishmak529-sys.github.io/github-repo--agent/)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Google Gemini](https://img.shields.io/badge/AI-Google_Gemini_API-4285F4?style=for-the-badge&logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![GitHub Actions](https://img.shields.io/badge/Automation-GitHub_Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white)](https://github.com/features/actions)

🔗 **Live Auto-Updating Dashboard:** **[https://bhishmak529-sys.github.io/github-repo--agent/](https://bhishmak529-sys.github.io/github-repo--agent/)**

---

## ✨ Key Features

* **Two-Stage AI Pipeline:** Scans a candidate pool of trending repositories, uses Gemini as an engineering judge to rank and pick the top repos matching your interests, and then performs a deep technical breakdown.
* **Grounded, Anti-Hallucination Analysis:** Inspects actual root files, dependency manifests (`pyproject.toml`, `requirements.txt`, `package.json`, `Cargo.toml`, `Dockerfile`, etc.), language ratios, latest releases, and recent commit messages alongside the cleaned README.
* **Engineering Health Score:** Automatically checks for licenses, dependency manifests, test directories, CI/Docker setups, releases, and recent maintenance activity.
* **Live Searchable Web Archive:** Auto-generates and updates `docs/data.json` on every run, powering a GitHub Pages dashboard with instant keyword search, language filters, and AI judge score filters (retaining up to 150 recent repositories).
* **Reliable 4-Hour Automation:** Uses a cloud-based Google Apps Script time-driven trigger to invoke GitHub Actions via `workflow_dispatch`, avoiding delayed or skipped free GitHub cron slots.
* **Zero Duplicate Reports:** Tracks previously covered repositories in `seen_repos.json` so every report brings fresh projects.
* **Fully Configurable:** Customize target topics, preferred languages, minimum star thresholds, excluded keywords, and report count via `config.yaml`.

---

## ⚙️ How It Works

```text
Google Apps Script (Every 4 Hours)
        │  POST workflow_dispatch
        ▼
GitHub Actions (Ubuntu Runner)
        │  runs agent.py
        ▼
1. Scrape GitHub Trending (daily/weekly/monthly) + Search API Fallbacks
2. Pre-filter (skip forks, archived repos, non-code repos, excluded keywords)
3. Stage 1 — Gemini AI Judge scores & selects Top N repos
4. Deep Inspect — Fetches manifests, commits, releases, contributors & cleaned README
5. Stage 2 — Gemini generates grounded Hinglish/English technical analysis
        ├──► Sends styled HTML report via Gmail SMTP
        └──► Updates docs/data.json & seen_repos.json ──► Auto-deploys GitHub Pages
```

---

## 📂 Project Structure

```text
github-repo--agent/
├── .github/workflows/
│   └── schedule.yml       # GitHub Actions workflow (runs agent & commits state)
├── docs/
│   ├── index.html         # Live searchable dashboard UI (GitHub Pages)
│   └── data.json          # Auto-updated JSON archive of analyzed repos
├── agent.py               # Core multi-stage scraping, AI judging & reporting script
├── config.yaml            # User interests, languages, filters & report settings
├── seen_repos.json        # Deduplication log of already-reported repositories
└── README.md              # Project documentation
```

---

## 🚀 Setup & Deployment

### 1. Clone Locally
```bash
git clone [https://github.com/bhishmak529-sys/github-repo--agent.git](https://github.com/bhishmak529-sys/github-repo--agent.git)
cd github-repo--agent
pip install requests python-dotenv markdown pyyaml
```

### 2. Configure Secrets
For local runs, create a `.env` file (keep it inside `.gitignore`). For cloud automation, add the same keys under **GitHub Repo → Settings → Secrets and variables → Actions**:

| Secret Name | Description |
| :--- | :--- |
| `GEMINI_API_KEY` | Google Gemini API key from Google AI Studio |
| `SENDER_EMAIL` | Gmail address used to send reports |
| `APP_PASSWORD` | 16-character Gmail App Password (without spaces) |
| `RECEIVER_EMAIL` | Destination email address for reports |

*(Note: `GITHUB_TOKEN` is automatically provided by GitHub Actions.)*

### 3. Run Locally or Deploy Live
* **Run locally:** `python agent.py`
* **Preview website locally:** `python -m http.server 8000 --directory docs` (open `http://localhost:8000`)
* **Enable GitHub Pages:** Go to **Settings → Pages → Source: Deploy from a branch → `main` / `/docs`**.
* **4-Hour Cloud Trigger:** Set up a Google Apps Script time-driven trigger (`Every 4 hours`) calling the GitHub Actions `dispatches` endpoint with a fine-grained PAT (`Actions: Read and write`).

---

## 🛠️ Customization (`config.yaml`)

Edit `config.yaml` to tailor the radar to your stack—no Python changes required:
* `report_count`: Number of top repositories included per report.
* `candidate_pool_size`: Number of trending candidates evaluated by the AI Judge.
* `min_stars`: Minimum star count filter.
* `interests` & `preferred_languages`: Topics and languages prioritized by the AI Judge.
* `exclude_keywords`: Terms to filter out (e.g., `awesome-`, `roadmap`, `cheatsheet`).
