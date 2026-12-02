import json
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import markdown
import requests
from dotenv import load_dotenv

sys.stdout.reconfigure(line_buffering=True)
load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))
MIN_TRENDING_STARS = 10000  # Kam se kam itne stars wali trending repos aayengi
MIN_MEGA_STARS = 15000      # Fallback active repos ke liye minimum stars


def clean_secret(name):
    raw = os.getenv(name) or ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    val = lines[0] if lines else ""
    if val.startswith(f"{name}="):
        val = val[len(name) + 1 :]
    val = val.strip().strip('"').strip("'")
    val = re.sub(r"[^\x21-\x7e]+", "", val)
    return val


GEMINI_API_KEY = clean_secret("GEMINI_API_KEY")
SENDER_EMAIL = clean_secret("SENDER_EMAIL")
APP_PASSWORD = clean_secret("APP_PASSWORD")
RECEIVER_EMAIL = clean_secret("RECEIVER_EMAIL")
GITHUB_TOKEN = clean_secret("GITHUB_TOKEN")

SEEN_FILE = "seen_repos.json"


def check_config():
    print(
        f"🔑 GEMINI_API_KEY: len={len(GEMINI_API_KEY)}, "
        f"valid_prefix={GEMINI_API_KEY.startswith('AIza')}"
    )
    print(f"📧 SENDER_EMAIL: has_@={'@' in SENDER_EMAIL}, len={len(SENDER_EMAIL)}")
    print(f"🔐 APP_PASSWORD: len={len(APP_PASSWORD)} (16 hona chahiye)")
    print(f"📬 RECEIVER_EMAIL: has_@={'@' in RECEIVER_EMAIL}, len={len(RECEIVER_EMAIL)}")


def load_seen_repos():
    if not os.path.exists(SEEN_FILE):
        return set()
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data) if isinstance(data, list) else set()
    except Exception:
        return set()


def save_seen_repos(seen_set):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, indent=2)


def github_headers(raw_readme=False):
    headers = {
        "Accept": "application/vnd.github.v3.raw"
        if raw_readme
        else "application/vnd.github.v3+json"
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"
    return headers


def scrape_github_trending(since="daily"):
    url = f"https://github.com/trending?since={since}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; GitHubTrendingAgent/1.0)"}
    try:
        res = requests.get(url, headers=headers, timeout=20)
        if res.status_code != 200:
            print(f"⚠️ Trending page ({since}) HTTP {res.status_code}")
            return []

        blocks = re.findall(
            r'<h2[^>]*class="[^"]*h3[^"]*"[^>]*>(.*?)</h2>',
            res.text,
            re.DOTALL,
        )
        repos = []
        for block in blocks:
            match = re.search(r'href="/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"', block)
            if match:
                full_name = match.group(1)
                if not full_name.startswith(("sponsors/", "login/")) and full_name not in repos:
                    repos.append(full_name)
        return repos
    except Exception as e:
        print(f"⚠️ GitHub Trending ({since}) fetch error: {e}")
        return []


def get_repo_details(full_name):
    url = f"https://api.github.com/repos/{full_name}"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            return res.json()
    except Exception as e:
        print(f"⚠️ Repo details fetch error ({full_name}): {e}")
    return None


def get_high_star_trending_repos(seen_repos, limit=3):
    selected = []
    selected_names = set()

    # 1. Official GitHub Trending (Daily + Weekly) mein se High-Star repos uthao
    print("🔥 Official GitHub Trending (Daily & Weekly) check kar raha hoon...")
    trending_names = []
    for period in ("daily", "weekly"):
        for name in scrape_github_trending(since=period):
            if name not in seen_repos and name not in trending_names:
                trending_names.append(name)

    trending_candidates = []
    for full_name in trending_names[:20]:
        details = get_repo_details(full_name)
        if details and details.get("stargazers_count", 0) >= MIN_TRENDING_STARS:
            details["_source"] = "🔥 GitHub Trending"
            trending_candidates.append(details)

    # Sabse zyada stars wali trending repos ko upar rakho
    trending_candidates.sort(key=lambda r: r.get("stargazers_count", 0), reverse=True)
    for repo in trending_candidates:
        full_name = repo["full_name"]
        if full_name not in selected_names:
            selected.append(repo)
            selected_names.add(full_name)
            if len(selected) == limit:
                return selected

    # 2. Agar 3 se kam mili, toh pichle 7 din mein active Mega-Star repos (15k+ stars) lao
    print(f"⭐ Active mega-repos ({MIN_MEGA_STARS:,}+ stars) search kar raha hoon...")
    last_week = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    search_url = "https://api.github.com/search/repositories"

    for page in range(1, 6):
        params = {
            "q": f"pushed:>{last_week} stars:>{MIN_MEGA_STARS}",
            "sort": "stars",
            "order": "desc",
            "per_page": 30,
            "page": page,
        }
        try:
            res = requests.get(search_url, headers=github_headers(), params=params, timeout=25)
            if res.status_code != 200:
                print("GitHub Search API Error:", res.status_code, res.text[:200])
                break

            items = res.json().get("items", [])
            if not items:
                break

            for repo in items:
                full_name = repo.get("full_name")
                if full_name and full_name not in seen_repos and full_name not in selected_names:
                    repo["_source"] = "⭐ Top Active Mega-Repo"
                    selected.append(repo)
                    selected_names.add(full_name)
                    if len(selected) == limit:
                        return selected
        except Exception as e:
            print(f"⚠️ Search API error (page {page}): {e}")
            break

    return selected


def get_readme(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    try:
        res = requests.get(url, headers=github_headers(raw_readme=True), timeout=25)
        return res.text[:2500] if res.status_code == 200 else "README available nahi hai."
    except Exception:
        return "README available nahi hai."


def get_gemini_models():
    preferred = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash"]
    if not GEMINI_API_KEY:
        return []

    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        res = requests.get(url, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=15)
        if res.status_code == 200:
            skip_words = ("tts", "image", "audio", "live", "embedding", "vision", "2.5", "2.0", "1.5")
            available = []
            for m in res.json().get("models", []):
                methods = m.get("supportedGenerationMethods", [])
                name = m.get("name", "").replace("models/", "")
                lower_name = name.lower()
                if (
                    "generateContent" in methods
                    and "flash" in lower_name
                    and not any(w in lower_name for w in skip_words)
                ):
                    available.append(name)

            if available:
                ordered = [m for m in preferred if m in available]
                for m in available:
                    if m not in ordered:
                        ordered.append(m)
                print(f"🤖 Models to try: {ordered[:3]}")
                return ordered[:3]
    except Exception as e:
        print(f"⚠️ Model list fetch error: {e}")

    return preferred


def build_fallback_report(repo_entries, reason):
    report = "# 🚀 Top Trending High-Star GitHub Repositories\n\n"
    report += f"> *Note: {reason}*\n\n"
    for idx, (repo, _) in enumerate(repo_entries, 1):
        desc = repo.get("description") or "No description provided."
        lang = repo.get("language") or "N/A"
        stars = f"{repo['stargazers_count']:,}"
        tag = repo.get("_source", "🔥 Trending")
        report += (
            f"## {idx}. [{repo['full_name']}]({repo['html_url']}) ⭐ {stars} ({tag})\n\n"
            f"- **Language:** {lang}\n"
            f"- **Description:** {desc}\n"
            f"- **URL:** {repo['html_url']}\n\n---\n\n"
        )
    return report


def generate_combined_report(repo_entries, models):
    if not GEMINI_API_KEY:
        return build_fallback_report(repo_entries, "GEMINI_API_KEY secret missing hai.")

    repo_blocks = []
    for idx, (repo, readme) in enumerate(repo_entries, 1):
        stars = f"{repo['stargazers_count']:,}"
        repo_blocks.append(
            f"### Repo {idx}\n"
            f"Name: {repo['full_name']}\n"
            f"Tag: {repo.get('_source', '🔥 Trending')}\n"
            f"Stars: {stars}\n"
            f"Language: {repo.get('language') or 'N/A'}\n"
            f"Description: {repo.get('description') or 'N/A'}\n"
            f"URL: {repo['html_url']}\n"
            f"README:\n{readme}\n"
        )

    prompt = (
        "Ek senior software engineer ki tarah neeche di gayi saari top high-star GitHub repositories ki clear aur structured report "
        "Hinglish mein Markdown format mein banao.\n\n"
        "Har repo ke liye heading mein exact Repo Name (clickable Markdown link ke saath), Stars count, aur Tag likho, aur yeh 4 sections cover karo:\n"
        "1. **Project Overview:** Yeh project kya karta hai aur itna popular kyun hai?\n"
        "2. **Key Features & Tech Stack:** Main features aur kaunsi tech/language use hui hai?\n"
        "3. **Use Case:** Developers isse kahan aur kyun use kar sakte hain?\n"
        "4. **Quick Start:** Setup ya use karne ke basic steps.\n\n"
        + "\n---\n".join(repo_blocks)
    )

    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    last_error = "Gemini API abhi unavailable hai."
    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            res = requests.post(url, headers=headers, json=payload, timeout=35)
            if res.status_code == 200:
                candidates = res.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        print(f"✅ Combined AI report generated using {model_name}")
                        return "# 🚀 Top Trending High-Star GitHub Repositories\n\n" + text
            elif res.status_code == 429:
                print(f"⚠️ {model_name}: Quota exceeded (429)")
                last_error = "Gemini API ka free quota abhi limit par hai, isliye basic repo details bheji gayi hain."
            else:
                print(f"⚠️ {model_name} HTTP {res.status_code}: {res.text[:200]}")
                last_error = f"Gemini API error ({res.status_code}), isliye basic repo details bheji gayi hain."
        except Exception as e:
            print(f"⚠️ {model_name} error: {e}")
        time.sleep(2)

    return build_fallback_report(repo_entries, last_error)


def send_email(subject, markdown_body):
    if not SENDER_EMAIL or "@" not in SENDER_EMAIL:
        raise ValueError("SENDER_EMAIL secret galat ya empty hai!")
    if not RECEIVER_EMAIL or "@" not in RECEIVER_EMAIL:
        raise ValueError("RECEIVER_EMAIL secret galat ya empty hai!")
    if not APP_PASSWORD or len(APP_PASSWORD) != 16:
        raise ValueError(
            f"APP_PASSWORD galat hai (current length={len(APP_PASSWORD)}). "
            "Gmail ka 16-letter App Password (bina spaces ke) GitHub Secret mein daalo."
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL

    html_content = markdown.markdown(markdown_body, extensions=["fenced_code", "tables"])
    styled_html = f"""
    <html>
      <body style="font-family: Arial, sans-serif; line-height: 1.6; color: #222; max-width: 720px; margin: auto; padding: 20px;">
        {html_content}
      </body>
    </html>
    """

    msg.set_content(markdown_body)
    msg.add_alternative(styled_html, subtype="html")

    last_err = None
    for port in (587, 465):
        try:
            if port == 587:
                with smtplib.SMTP("smtp.gmail.com", 587, timeout=25) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(SENDER_EMAIL, APP_PASSWORD)
                    server.send_message(msg)
            else:
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25) as server:
                    server.ehlo()
                    server.login(SENDER_EMAIL, APP_PASSWORD)
                    server.send_message(msg)
            print(f"✅ Email successfully sent via port {port}!")
            return
        except smtplib.SMTPAuthenticationError as e:
            raise RuntimeError(
                "Gmail login reject ho gaya! Check karo: SENDER_EMAIL sahi ho aur APP_PASSWORD normal Gmail password nahi, "
                "balki Google Account > Security > App passwords se bana 16-letter password ho."
            ) from e
        except Exception as e:
            print(f"⚠️ Port {port} fail hua: {type(e).__name__}: {e}")
            last_err = e

    raise RuntimeError(f"Gmail SMTP dono ports (587, 465) par fail hua: {last_err}")


def run_agent():
    check_config()
    models = get_gemini_models()

    seen_repos = load_seen_repos()
    repos = get_high_star_trending_repos(seen_repos, limit=3)

    if not repos:
        print("Koi nayi high-star trending repo nahi mili.")
        return

    repo_entries = []
    for index, repo in enumerate(repos, 1):
        full_name = repo["full_name"]
        stars = f"{repo['stargazers_count']:,}"
        print(f"📄 ({index}/{len(repos)}) README fetch kar raha hoon: {full_name} (⭐ {stars})...")
        readme = get_readme(repo["owner"]["login"], repo["name"])
        repo_entries.append((repo, readme))

    full_report = generate_combined_report(repo_entries, models)

    now_ist = datetime.now(IST).strftime("%d %b, %I:%M %p IST")
    print("📧 Gmail par report bhej raha hoon...")
    send_email(f"🔥 Top Trending GitHub Report ({now_ist})", full_report)

    seen_repos.update(repo["full_name"] for repo, _ in repo_entries)
    save_seen_repos(seen_repos)
    print("✅ Done! Report bhej di gayi aur seen_repos.json update ho gayi.")


if __name__ == "__main__":
    run_agent()
