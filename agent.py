import json
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import markdown
import requests
from dotenv import load_dotenv

sys.stdout.reconfigure(line_buffering=True)
load_dotenv()


def clean_secret(name):
    raw = os.getenv(name) or ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    val = lines[0] if lines else ""
    if val.startswith(f"{name}="):
        val = val[len(name) + 1 :]
    val = val.strip().strip('"').strip("'")
    # Saare spaces, newlines, aur invisible/non-ASCII characters hatao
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
        f"🔑 Config Check -> GEMINI_API_KEY: len={len(GEMINI_API_KEY)}, "
        f"starts_with_AIza={GEMINI_API_KEY.startswith('AIza')}"
    )
    print(f"📧 Config Check -> SENDER_EMAIL: has_@={'@' in SENDER_EMAIL}, len={len(SENDER_EMAIL)}")
    print(f"🔐 Config Check -> APP_PASSWORD: len={len(APP_PASSWORD)} (16 hona chahiye)")
    print(f"📬 Config Check -> RECEIVER_EMAIL: has_@={'@' in RECEIVER_EMAIL}, len={len(RECEIVER_EMAIL)}")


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


def get_popular_repos(seen_repos, limit=3):
    last_week = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    url = (
        f"https://api.github.com/search/repositories"
        f"?q=created:>{last_week}&sort=stars&order=desc&per_page=20"
    )
    headers = {"Accept": "application/vnd.github.v3+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"

    res = requests.get(url, headers=headers, timeout=25)
    if res.status_code != 200:
        print("GitHub API Error:", res.status_code, res.text[:200])
        return []

    items = res.json().get("items", [])
    fresh_repos = []
    for repo in items:
        full_name = repo.get("full_name")
        if full_name and full_name not in seen_repos:
            fresh_repos.append(repo)
            if len(fresh_repos) == limit:
                break
    return fresh_repos


def get_readme(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    headers = {"Accept": "application/vnd.github.v3.raw"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"

    res = requests.get(url, headers=headers, timeout=25)
    return res.text[:4500] if res.status_code == 200 else "README available nahi hai."


def get_gemini_models():
    preferred = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    if not GEMINI_API_KEY:
        return []
    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        res = requests.get(url, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=15)
        if res.status_code == 200:
            skip_words = ("tts", "image", "audio", "live", "embedding", "vision")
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
                print(f"🤖 Available Gemini models: {ordered[:4]}")
                return ordered[:4]
        else:
            print(f"⚠️ Model list fetch failed ({res.status_code}): {res.text[:200]}")
    except Exception as e:
        print(f"⚠️ Model list check error: {e}")
    return preferred


def fallback_report(repo_data, reason):
    desc = repo_data.get("description") or "No description provided."
    return (
        f"**Description:** {desc}\n\n"
        f"**Language:** {repo_data.get('language') or 'N/A'}\n\n"
        f"**Link:** {repo_data['html_url']}\n\n"
        f"*({reason})*"
    )


def generate_report(repo_data, readme_text, models):
    if not GEMINI_API_KEY:
        return fallback_report(repo_data, "GEMINI_API_KEY secret missing hai.")

    prompt = (
        "Ek senior software engineer ki tarah is GitHub repository ki clear aur structured report Hinglish mein banao:\n\n"
        f"Repo Name: {repo_data['full_name']}\n"
        f"Stars: {repo_data['stargazers_count']}\n"
        f"Language: {repo_data.get('language') or 'N/A'}\n"
        f"Description: {repo_data.get('description') or 'N/A'}\n"
        f"URL: {repo_data['html_url']}\n\n"
        f"README Content:\n{readme_text}\n\n"
        "Yeh 4 sections zaroor likho:\n"
        "1. **Project Overview:** Yeh project kya karta hai?\n"
        "2. **Key Features & Tech Stack:** Main features aur kaunsi tech/language use hui hai?\n"
        "3. **Use Case:** Developers isse kahan aur kyun use kar sakte hain?\n"
        "4. **Quick Start:** Setup ya use karne ke basic steps."
    )

    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            res = requests.post(url, headers=headers, json=payload, timeout=25)
            if res.status_code == 200:
                candidates = res.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        print(f"✅ Summary generated using {model_name}")
                        return text
            else:
                print(f"⚠️ {model_name} HTTP {res.status_code}: {res.text[:200]}")
        except Exception as e:
            print(f"⚠️ {model_name} error: {e}")
        time.sleep(1)

    return fallback_report(repo_data, "Gemini servers abhi busy hain, isliye basic details bheji gayi hain.")


def send_email(subject, markdown_body):
    if not SENDER_EMAIL or "@" not in SENDER_EMAIL:
        raise ValueError("SENDER_EMAIL secret galat ya empty hai!")
    if not RECEIVER_EMAIL or "@" not in RECEIVER_EMAIL:
        raise ValueError("RECEIVER_EMAIL secret galat ya empty hai!")
    if not APP_PASSWORD:
        raise ValueError("APP_PASSWORD secret empty hai!")
    if len(APP_PASSWORD) != 16:
        print(f"⚠️ Warning: APP_PASSWORD ki length {len(APP_PASSWORD)} hai (Gmail App Password 16 letters ka hota hai).")

    msg = MIMEMultipart("alternative")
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

    msg.attach(MIMEText(markdown_body, "plain", "utf-8"))
    msg.attach(MIMEText(styled_html, "html", "utf-8"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=25) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(SENDER_EMAIL, APP_PASSWORD)
            server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())
        return
    except Exception as e:
        print(f"⚠️ Port 587 fail hua ({type(e).__name__}: {e}), Port 465 try kar raha hoon...")

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25) as server:
        server.ehlo()
        server.login(SENDER_EMAIL, APP_PASSWORD)
        server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())


def run_agent():
    check_config()
    models = get_gemini_models()

    seen_repos = load_seen_repos()
    print("🔍 Nayi trending repos dhundh raha hoon...")
    repos = get_popular_repos(seen_repos, limit=3)

    if not repos:
        print("Koi nayi repo nahi mili.")
        return

    full_report = "# 🚀 GitHub Trending Repositories Report\n\n"
    newly_processed = []

    for index, repo in enumerate(repos, 1):
        full_name = repo["full_name"]
        print(f"📄 ({index}/{len(repos)}) Analyze kar raha hoon: {full_name}...")
        readme = get_readme(repo["owner"]["login"], repo["name"])
        report = generate_report(repo, readme, models)
        full_report += (
            f"## {index}. [{full_name}]({repo['html_url']}) ⭐ {repo['stargazers_count']}\n\n"
            f"{report}\n\n---\n\n"
        )
        newly_processed.append(full_name)

    print("📧 Gmail par report bhej raha hoon...")
    send_email(
        f"🔥 GitHub Trending Report ({datetime.now().strftime('%d %b, %I:%M %p')})",
        full_report,
    )

    seen_repos.update(newly_processed)
    save_seen_repos(seen_repos)
    print("✅ Done! Report bhej di gayi aur seen_repos.json update ho gayi.")


if __name__ == "__main__":
    run_agent()
