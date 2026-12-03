# 🚀 Autonomous GitHub Trending AI Agent

![Python](https://img.shields.io/badge/Python-3.11-blue?logo=python&logoColor=white)
![Gemini API](https://img.shields.io/badge/AI-Google%20Gemini-8E75B2?logo=google&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/Automation-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)
![Schedule](https://img.shields.io/badge/Runs-Every%204%20Hours-brightgreen)

An autonomous, **two-stage AI research agent** that tracks the fastest-growing repositories on GitHub, filters out hype and low-effort lists, inspects real source code metadata, and delivers grounded, card-style technical deep-dive reports directly to Gmail every 4 hours.

---

## 🧠 System Architecture

```mermaid
flowchart LR
    A[GitHub Trending Scraper<br/>Daily & Weekly Velocity] --> B[Strict Pre-Filter<br/>Skip Forks, Docs-only & Lists]
    B --> C[Stage 1: AI Judge<br/>Scores Top 15 -> Picks Top 3]
    C --> D[Codebase Inspector<br/>Manifests, Commits, Releases & Stats]
    D --> E[Stage 2: Grounded AI Analyst<br/>Anti-Hallucination JSON Report]
    E --> F[HTML Card Newsletter<br/>Gmail SMTP]
    E --> G[State Persistence<br/>Auto-Commit seen_repos.json]
```

---

## ✨ Key Features

* **Velocity-Based Fast-Trending Engine:** Tracks live star growth (`+X stars today / this week`) from GitHub Daily & Weekly Trending (with a 5-day viral repo fallback) instead of relying on stale total star counts.
* **Strict Code Pre-Filtering:** Automatically skips forks, archived repos, curated lists (`awesome-*`, roadmaps, cheatsheets), and non-code repositories.
* **Two-Stage Gemini AI Pipeline:**
  * **Stage 1 (AI Judge):** Evaluates a pool of up to 15 trending candidates against user-defined interests and preferred languages, assigning a `/10` score and verdict to pick the top 3 engineering gems.
  * **Stage 2 (Grounded Analyst):** Generates structured Hinglish/English technical breakdowns strictly grounded in real repository artifacts to prevent hallucinated commands or libraries.
* **Deep Codebase Inspection:** Fetches actual dependency manifests (`pyproject.toml`, `requirements.txt`, `package.json`, `Cargo.toml`, `go.mod`, `Dockerfile`), the 5 most recent commits, latest release tags, contributor counts, language percentages, and a badge-stripped README.
* **Objective Engineering Health Score (`/10`):** Programmatically verifies open-source license, dependency files, test directories, CI/Docker configuration, releases, and recent maintenance activity.
* **Config-Driven Personalization (`config.yaml`):** Tune interests, preferred languages, minimum stars, excluded keywords, and report language without touching Python code.
* **Zero-Repeat Memory:** Automatically commits analyzed repositories to `seen_repos.json` via `github-actions[bot]` so no repository is ever emailed twice.

---

## 📂 Project Structure

```text
github-repo--agent/
├── .github/
│   └── workflows/
│       └── schedule.yml     # Automated GitHub Actions workflow (runs every 4 hours)
├── agent.py                 # Core scraping, 2-stage Gemini pipeline, inspection & SMTP engine
├── config.yaml              # User-configurable interests, filters, and report settings
├── seen_repos.json          # Persistent deduplication memory (auto-updated by bot)
└── README.md                # Project documentation
```

---

## 🛠️ Tech Stack

| Component | Technology |
| :--- | :--- |
| **Core Language** | Python 3.11 |
| **AI / LLM Engine** | Google Gemini REST API (Structured JSON Output) |
| **Data Collection** | GitHub REST API v3 + Trending Velocity Scraper (`requests`) |
| **Configuration & State** | YAML (`pyyaml`), JSON (`seen_repos.json`) |
| **Email Rendering & Delivery** | HTML/CSS Card Templates, `markdown`, Gmail SMTP (`smtplib`) |
| **Orchestration & Scheduling** | GitHub Actions (`cron: '0 */4 * * *'`) |

---

## ⚙️ Setup & Deployment

### 1. Clone the Repository
```bash
git clone [https://github.com/bhishmak529-sys/github-repo--agent.git](https://github.com/bhishmak529-sys/github-repo--agent.git)
cd github-repo--agent
```

### 2. Configure Repository Secrets
Go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret Name | Description |
| :--- | :--- |
| `GEMINI_API_KEY` | API key from Google AI Studio |
| `SENDER_EMAIL` | Gmail address sending the report |
| `APP_PASSWORD` | 16-character Google App Password (without spaces) |
| `RECEIVER_EMAIL` | Destination email address for reports |

*(Note: `GITHUB_TOKEN` is automatically provided by GitHub Actions.)*

### 3. Customize Filters (`config.yaml`)
Edit `config.yaml` to tailor the AI Judge to your stack and domains:

```yaml
report_count: 3
candidate_pool_size: 15
min_stars: 100
require_real_code: true
skip_forks: true
interests:
  - "AI & Machine Learning"
  - "AI Agents & LLMs"
  - "Python Tools & Automation"
preferred_languages:
  - "Python"
  - "TypeScript"
  - "C++"
report_language: "Hinglish"
```

### 4. Run Manually or Wait for Schedule
* **Automatic:** Runs every 4 hours via `.github/workflows/schedule.yml`.
* **Manual Trigger:** Go to **Actions → GitHub Trending Repo Agent → Run workflow**.

---

## 📸 Sample Email Report

> *(Tip: Replace this note with a screenshot of your Gmail card report by uploading an image to the repo and linking it as `![Sample Report](assets/report-preview.png)`.)*

---

## 🗺️ Roadmap

- [x] Automated 4-hour GitHub Actions pipeline
- [x] Velocity-based fast-trending detection
- [x] 2-Stage Gemini AI Judge + `config.yaml` interest filtering
- [x] Manifest, commit, and engineering health inspection
- [ ] Auto-updating public web dashboard via GitHub Pages (`docs/index.html`)
- [ ] Instant Telegram Bot alerts for `9.0+/10` high-score repositories
- [ ] Weekly AI ecosystem trend digest# github-repo--agent
