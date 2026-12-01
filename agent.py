import json
import os
import smtplib
import sys
import time
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import markdown
import requests
from dotenv import load_dotenv
from google import genai

sys.stdout.reconfigure(line_buffering=True)
load_dotenv()


def clean_env(name, remove_spaces=False):
    raw = os.getenv(name) or ""
    if "\n" in raw.strip() or "\r" in raw.strip():
        print(f"⚠️ Warning: {name} mein multiple lines mili hain, sirf pehli line use kar raha hoon.")
        raw = next((line for line in raw.splitlines() if line.strip()), "")
    val = raw.strip().strip('"').strip("'")
    if val.startswith(f"{name}="):
        val = val[len(name) + 1 :].strip().strip('"').strip("'")
    if remove_spaces:
        val = val.replace(" ", "")
    return val


GEMINI_API_KEY = clean_env("GEMINI_API_KEY", remove_spaces=True)
SENDER_EMAIL = clean_env("SENDER_EMAIL", remove_spaces=True)
APP_PASSWORD = clean_env("APP_PASSWORD", remove_spaces=True)
RECEIVER_EMAIL = clean_env("RECEIVER_EMAIL", remove_spaces=True)
GITHUB_TOKEN = clean_env("GITHUB_TOKEN", remove_spaces=True)

SEEN_FILE = "seen_repos.json"


def check_config():
    print(
        f"🔑 Config Check -> GEMINI_API_KEY: len={len(GEMINI_API_KEY)}, "
        f"starts_with_AIza={GEMINI_API_KEY.startswith('AIza')}, ascii={GEMINI_API_KEY.isascii()}"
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

    res = requests.get(url, headers=headers, timeout=30)
    if res.status_code != 200:
        print("GitHub API Error:", res.status_code, res.text)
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

    res = requests.get(url, headers=headers, timeout=30)
    return res.text[:5000] if res.status_code == 200 else "README available nahi hai."


def generate_report(client, repo_data, readme_text):
    if not client:
        desc = repo_data.get("description") or "No description provided."
        return f"**Description:** {desc}\n\n**Link:** {repo_data['html_url']}\n\n*(GEMINI_API_KEY missing/invalid hai.)*"

    prompt = f"""
    Ek senior software engineer ki tarah is GitHub repository ki clear aur structured report Hinglish mein banao:

    Repo Name: {repo_data['full_name']}
    Stars: {repo_data['stargazers_count']}
    Language: {repo_data.get('language') or 'N/A'}
    Description: {repo_data.get('description') or 'N/A'}
    URL: {repo_data['html_url']}

    README Content:
    {readme_text}

    Yeh 4 sections zaroor likho:
    1. **Project Overview:** Yeh project kya karta hai?
    2. **Key Features & Tech Stack:** Main features aur kaunsi tech/language use hui hai?
    3. **Use Case:** Developers isse kahan aur kyun use kar sakte hain?
    4. **Quick Start:** Setup ya use karne ke basic steps.
    """

    models_to_try = ["gemini-3.8-flash", "gemini-flash-latest"]

    for model_name in models_to_try:
        for attempt in range(2):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                )
                if response.text:
                    return response.text
            except Exception as e:
                print(f"⚠️ {model_name} (attempt {attempt + 1}) fail hua: {e}")
                time.sleep(3)

    desc = repo_data.get("description") or "No description provided."
    return (
        f"**Description:** {desc}\n\n"
        f"**Language:** {repo_data.get('language') or 'N/A'}\n\n"
        f"**Link:** {repo_data['html_url']}\n\n"
        f"*(Gemini model temporary high demand ki wajah se respond nahi kar paaya.)*"
    )


def send_email(subject, markdown_body):
    if not SENDER_EMAIL or not APP_PASSWORD or not RECEIVER_EMAIL:
        raise ValueError("SENDER_EMAIL, APP_PASSWORD, ya RECEIVER_EMAIL secret empty hai!")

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

    msg.attach(MIMEText(markdown_body, "plain"))
    msg.attach(MIMEText(styled_html, "html"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(SENDER_EMAIL, APP_PASSWORD)
            server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())
    except Exception as e:
        print(f"⚠️ Port 587 fail hua ({e}), Port 465 try kar raha hoon...")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(SENDER_EMAIL, APP_PASSWORD)
            server.sendmail(SENDER_EMAIL, RECEIVER_EMAIL, msg.as_string())


def run_agent():
    check_config()
    client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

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
        report = generate_report(client, repo, readme)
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
