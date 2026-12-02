import html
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


def format_date(iso_str):
    if not iso_str:
        return "N/A"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y")
    except Exception:
        return iso_str[:10]


def scrape_fast_trending(since="daily"):
    url = f"https://github.com/trending?since={since}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; GitHubTrendingAgent/3.0)"}
    try:
        res = requests.get(url, headers=headers, timeout=20)
        if res.status_code != 200:
            print(f"⚠️ Trending page ({since}) HTTP {res.status_code}")
            return []

        articles = re.findall(
            r'<article[^>]*class="[^"]*Box-row[^"]*"[^>]*>(.*?)</article>',
            res.text,
            re.DOTALL,
        )

        results = []
        seen_in_page = set()
        for article in articles:
            repo_match = re.search(
                r'<h2[^>]*>.*?href="/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"',
                article,
                re.DOTALL,
            )
            if not repo_match:
                continue

            full_name = repo_match.group(1)
            if full_name.startswith(("sponsors/", "login/")) or full_name in seen_in_page:
                continue
            seen_in_page.add(full_name)

            gain_match = re.search(
                r'([\d,]+)\s+stars\s+(?:today|this\s+week)',
                article,
                re.IGNORECASE,
            )
            stars_gained = int(gain_match.group(1).replace(",", "")) if gain_match else 0

            results.append(
                {
                    "full_name": full_name,
                    "stars_gained": stars_gained,
                    "period": since,
                }
            )

        results.sort(key=lambda item: item["stars_gained"], reverse=True)
        return results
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


def get_contributors_count(owner, repo):
    for query in ("per_page=1&anon=true", "per_page=1"):
        url = f"https://api.github.com/repos/{owner}/{repo}/contributors?{query}"
        try:
            res = requests.get(url, headers=github_headers(), timeout=15)
            if res.status_code == 200:
                link = res.headers.get("Link", "")
                match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
                if match:
                    return f"{int(match.group(1)):,}"
                data = res.json()
                if isinstance(data, list):
                    return f"{len(data):,}"
            elif res.status_code == 204:
                return "0"
        except Exception:
            pass
    return "N/A"


def get_languages_breakdown(owner, repo, fallback_lang):
    url = f"https://api.github.com/repos/{owner}/{repo}/languages"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict) and data:
                total_bytes = sum(data.values())
                if total_bytes > 0:
                    sorted_langs = sorted(data.items(), key=lambda x: x[1], reverse=True)[:4]
                    parts = [
                        f"{lang} ({(size / total_bytes) * 100:.1f}%)"
                        for lang, size in sorted_langs
                    ]
                    return " • ".join(parts)
    except Exception:
        pass
    return fallback_lang or "N/A"


def get_repo_structure(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/contents"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            items = res.json()
            if isinstance(items, list):
                names = [
                    f"{item['name']}/" if item.get("type") == "dir" else item["name"]
                    for item in items[:22]
                    if "name" in item
                ]
                return ", ".join(names)
    except Exception:
        pass
    return "Structure unavailable"


def get_readme(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    try:
        res = requests.get(url, headers=github_headers(raw_readme=True), timeout=25)
        return res.text[:2800] if res.status_code == 200 else "README available nahi hai."
    except Exception:
        return "README available nahi hai."


def enrich_repo(repo):
    owner = repo["owner"]["login"]
    name = repo["name"]
    license_info = repo.get("license") or {}
    homepage = (repo.get("homepage") or "").strip()
    if homepage and not homepage.startswith(("http://", "https://")):
        homepage = ""

    return {
        "full_name": repo["full_name"],
        "html_url": repo["html_url"],
        "homepage": homepage,
        "description": repo.get("description") or "No description provided.",
        "velocity": repo.get("_velocity", "🔥 Fast Trending"),
        "stars": f"{repo.get('stargazers_count', 0):,}",
        "forks": f"{repo.get('forks_count', 0):,}",
        "open_issues": f"{repo.get('open_issues_count', 0):,}",
        "contributors": get_contributors_count(owner, name),
        "primary_language": repo.get("language") or "N/A",
        "languages_breakdown": get_languages_breakdown(owner, name, repo.get("language")),
        "license": license_info.get("spdx_id") or license_info.get("name") or "No License",
        "created_at": format_date(repo.get("created_at")),
        "updated_at": format_date(repo.get("pushed_at")),
        "topics": (repo.get("topics") or [])[:6],
        "structure": get_repo_structure(owner, name),
        "readme": get_readme(owner, name),
    }


def get_fastest_trending_repos(seen_repos, limit=3):
    selected = []
    selected_names = set()

    for period in ("daily", "weekly"):
        label = "today" if period == "daily" else "this week"
        print(f"🚀 Fastest {period} trending repos check kar raha hoon...")
        candidates = scrape_fast_trending(since=period)

        for item in candidates:
            full_name = item["full_name"]
            if full_name in seen_repos or full_name in selected_names:
                continue

            details = get_repo_details(full_name)
            if not details:
                continue

            gained = item["stars_gained"]
            details["_velocity"] = (
                f"🔥 +{gained:,} stars {label}"
                if gained > 0
                else f"🔥 Trending {period.capitalize()}"
            )
            selected.append(details)
            selected_names.add(full_name)
            if len(selected) == limit:
                return selected

    print("⚡ Last 3 days ki fastest-growing viral repos search kar raha hoon...")
    last_3_days = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
    search_url = "https://api.github.com/search/repositories"
    params = {
        "q": f"created:>{last_3_days}",
        "sort": "stars",
        "order": "desc",
        "per_page": 20,
    }
    try:
        res = requests.get(search_url, headers=github_headers(), params=params, timeout=25)
        if res.status_code == 200:
            for repo in res.json().get("items", []):
                full_name = repo.get("full_name")
                if full_name and full_name not in seen_repos and full_name not in selected_names:
                    repo["_velocity"] = "⚡ Viral New Repo (Last 3 Days)"
                    selected.append(repo)
                    selected_names.add(full_name)
                    if len(selected) == limit:
                        return selected
    except Exception as e:
        print(f"⚠️ Search API error: {e}")

    return selected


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


def normalize_field(value, default="N/A"):
    if not value:
        return default
    if isinstance(value, list):
        return "\n".join(f"- {str(v).strip()}" for v in value if str(v).strip())
    return str(value).strip()


def generate_ai_analysis(enriched_repos, models):
    if not GEMINI_API_KEY:
        return {}, "GEMINI_API_KEY secret missing hai."

    repo_blocks = []
    for idx, r in enumerate(enriched_repos, 1):
        repo_blocks.append(
            f"### Repo {idx}\n"
            f"full_name: {r['full_name']}\n"
            f"velocity: {r['velocity']}\n"
            f"stars: {r['stars']} | forks: {r['forks']} | contributors: {r['contributors']} | open_issues: {r['open_issues']}\n"
            f"languages: {r['languages_breakdown']}\n"
            f"license: {r['license']} | created: {r['created_at']} | updated: {r['updated_at']}\n"
            f"topics: {', '.join(r['topics']) or 'None'}\n"
            f"description: {r['description']}\n"
            f"top_level_files: {r['structure']}\n"
            f"readme:\n{r['readme']}\n"
        )

    prompt = (
        "Tum ek senior software engineer aur tech analyst ho. Neeche di gayi GitHub repositories ka deep analysis "
        "simple, clear Hinglish mein karo.\n"
        "Sirf ek valid JSON array return karo (koi extra text nahi). Har repository ke liye EXACT yeh keys honi chahiye:\n"
        '[\n'
        '  {\n'
        '    "full_name": "exact owner/repo",\n'
        '    "what_it_does": "3-4 lines mein clear batao ki iss code se actual mein kya hota hai aur yeh kaunsi problem solve karta hai.",\n'
        '    "why_trending": "2-3 lines mein batao ki developers isko itni tezi se star kyun kar rahe hain.",\n'
        '    "tech_and_architecture": "Languages aur top-level files dekh kar batao ki tech stack, frameworks aur project structure kaisa hai.",\n'
        '    "difficulty_and_rating": "Beginner / Intermediate / Advanced | Score: X.X/10 (short 1-line reason)",\n'
        '    "pros_and_cons": "Markdown bullets mein 2-3 main strengths aur 1-2 limitations.",\n'
        '    "use_case_and_idea": "Developers isse real life mein kahan use kar sakte hain + ek practical mini-project idea jo isse banaya ja sake.",\n'
        '    "quick_start": "Markdown bullets ya short commands mein setup/use karne ke basic steps."\n'
        '  }\n'
        ']\n\n'
        + "\n---\n".join(repo_blocks)
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.4,
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    last_error = "Gemini API abhi unavailable hai."
    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            res = requests.post(url, headers=headers, json=payload, timeout=45)
            if res.status_code == 200:
                candidates = res.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    raw_text = "".join(p.get("text", "") for p in parts).strip()
                    cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.DOTALL).strip()
                    parsed = json.loads(cleaned_json)

                    if isinstance(parsed, dict) and "repositories" in parsed:
                        parsed = parsed["repositories"]

                    if isinstance(parsed, list) and parsed:
                        analysis_map = {}
                        for idx, item in enumerate(parsed):
                            if not isinstance(item, dict):
                                continue
                            key = str(item.get("full_name", "")).strip().lower()
                            if key:
                                analysis_map[key] = item
                            elif idx < len(enriched_repos):
                                analysis_map[enriched_repos[idx]["full_name"].lower()] = item
                        if analysis_map:
                            print(f"✅ Deep JSON analysis generated using {model_name}")
                            return analysis_map, None
            elif res.status_code == 429:
                print(f"⚠️ {model_name}: Quota exceeded (429)")
                last_error = "Gemini API ka free quota abhi limit par hai, isliye GitHub metadata bheja gaya hai."
            else:
                print(f"⚠️ {model_name} HTTP {res.status_code}: {res.text[:200]}")
                last_error = f"Gemini API error ({res.status_code}), isliye GitHub metadata bheja gaya hai."
        except Exception as e:
            print(f"⚠️ {model_name} error: {e}")
        time.sleep(2)

    return {}, last_error


def md_to_html(text):
    return markdown.markdown(normalize_field(text), extensions=["fenced_code", "tables"])


def build_email_content(enriched_repos, analysis_map, ai_note, now_ist):
    plain_lines = [f"🚀 GitHub Fast-Trending Deep Dive ({now_ist})", "=" * 52, ""]
    if ai_note:
        plain_lines.append(f"Note: {ai_note}\n")

    cards_html = []

    for idx, r in enumerate(enriched_repos, 1):
        ai = analysis_map.get(r["full_name"].lower(), {})
        what_it_does = normalize_field(ai.get("what_it_does"), r["description"])
        why_trending = normalize_field(ai.get("why_trending"), "High developer engagement aur fast star growth.")
        tech_arch = normalize_field(ai.get("tech_and_architecture"), f"Languages: {r['languages_breakdown']}\nFiles: {r['structure']}")
        difficulty = normalize_field(ai.get("difficulty_and_rating"), "Not rated")
        pros_cons = normalize_field(ai.get("pros_and_cons"), "Details README mein dekhein.")
        use_case = normalize_field(ai.get("use_case_and_idea"), "GitHub repo link par use cases check karein.")
        quick_start = normalize_field(ai.get("quick_start"), f"`git clone {r['html_url']}.git`")

        # Plain-text version
        plain_lines.extend(
            [
                f"{idx}. {r['full_name']} ({r['velocity']})",
                f"URL: {r['html_url']}",
                f"Stars: {r['stars']} | Forks: {r['forks']} | Contributors: {r['contributors']} | Issues: {r['open_issues']}",
                f"Languages: {r['languages_breakdown']} | License: {r['license']}",
                f"Created: {r['created_at']} | Last Updated: {r['updated_at']}",
                f"Difficulty & Rating: {difficulty}",
                f"\nIss Code Se Kya Hoga:\n{what_it_does}",
                f"\nWhy Trending:\n{why_trending}",
                f"\nTech Stack & Architecture:\n{tech_arch}",
                f"\nPros & Cons:\n{pros_cons}",
                f"\nUse Case & Mini-Project Idea:\n{use_case}",
                f"\nQuick Start:\n{quick_start}",
                "\n" + "-" * 52 + "\n",
            ]
        )

        # Topic pills
        topics_html = ""
        if r["topics"]:
            pills = "".join(
                f'<span style="display:inline-block;background:#eef2ff;color:#3730a3;font-size:12px;'
                f'padding:3px 9px;border-radius:12px;margin:0 6px 6px 0;">#{html.escape(t)}</span>'
                for t in r["topics"]
            )
            topics_html = f'<div style="margin:10px 0 14px 0;">{pills}</div>'

        demo_btn = ""
        if r["homepage"]:
            demo_btn = (
                f'<a href="{html.escape(r["homepage"])}" style="display:inline-block;background:#f3f4f6;color:#111827;'
                f'text-decoration:none;padding:9px 15px;border-radius:6px;font-size:13px;font-weight:600;'
                f'border:1px solid #d1d5db;margin-left:8px;">🌐 Live Demo / Docs</a>'
            )

        card = f"""
        <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;padding:22px;margin-bottom:24px;box-shadow:0 2px 6px rgba(0,0,0,0.04);">
          <div style="margin-bottom:8px;">
            <span style="display:inline-block;background:#fef3c7;color:#92400e;font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;">
              #{idx} • {html.escape(r["velocity"])}
            </span>
          </div>

          <h2 style="margin:8px 0 6px 0;font-size:21px;line-height:1.3;">
            <a href="{html.escape(r["html_url"])}" style="color:#1d4ed8;text-decoration:none;">{html.escape(r["full_name"])}</a>
          </h2>
          <p style="margin:0 0 12px 0;color:#4b5563;font-size:14px;">{html.escape(r["description"])}</p>

          {topics_html}

          <table width="100%" cellpadding="8" cellspacing="0" style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;margin-bottom:14px;font-size:13px;border-collapse:collapse;">
            <tr>
              <td style="border-bottom:1px solid #e5e7eb;width:33%;"><strong>⭐ Stars:</strong> {html.escape(r["stars"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;width:33%;"><strong>👥 Contributors:</strong> {html.escape(r["contributors"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;width:34%;"><strong>🍴 Forks:</strong> {html.escape(r["forks"])}</td>
            </tr>
            <tr>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>🐞 Open Issues:</strong> {html.escape(r["open_issues"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>⚖️ License:</strong> {html.escape(r["license"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>🕒 Updated:</strong> {html.escape(r["updated_at"])}</td>
            </tr>
            <tr>
              <td colspan="3"><strong>💻 Languages:</strong> {html.escape(r["languages_breakdown"])} &nbsp;|&nbsp; <strong>📅 Created:</strong> {html.escape(r["created_at"])}</td>
            </tr>
          </table>

          <div style="background:#ecfdf5;border-left:4px solid #10b981;padding:10px 14px;border-radius:6px;margin-bottom:16px;font-size:13px;color:#065f46;">
            <strong>🎯 Level &amp; Rating:</strong> {html.escape(difficulty)}
          </div>

          <div style="font-size:14px;color:#1f2937;line-height:1.65;">
            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">💡 Iss Code Se Kya Hoga?</h3>
            {md_to_html(what_it_does)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🔥 Fast Trend Kyun Ho Raha Hai?</h3>
            {md_to_html(why_trending)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🛠️ Tech Stack &amp; Code Architecture</h3>
            {md_to_html(tech_arch)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">⚖️ Pros &amp; Cons</h3>
            {md_to_html(pros_cons)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🚀 Use Case &amp; Mini-Project Idea</h3>
            {md_to_html(use_case)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">⚡ Quick Start</h3>
            {md_to_html(quick_start)}
          </div>

          <div style="margin-top:18px;padding-top:14px;border-top:1px solid #e5e7eb;">
            <a href="{html.escape(r["html_url"])}" style="display:inline-block;background:#111827;color:#ffffff;text-decoration:none;padding:9px 15px;border-radius:6px;font-size:13px;font-weight:600;">📂 Open Repository</a>
            {demo_btn}
          </div>
        </div>
        """
        cards_html.append(card)

    note_banner = ""
    if ai_note:
        note_banner = (
            f'<div style="background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;padding:12px 16px;'
            f'border-radius:8px;margin-bottom:18px;font-size:13px;">⚠️ {html.escape(ai_note)}</div>'
        )

    full_html = f"""
    <html>
      <body style="margin:0;padding:20px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#111827;">
        <div style="max-width:740px;margin:0 auto;">
          <div style="background:linear-gradient(135deg,#111827,#1e3a8a);color:#ffffff;padding:24px;border-radius:12px;margin-bottom:22px;">
            <h1 style="margin:0 0 6px 0;font-size:22px;">🚀 GitHub Fast-Trending Deep Dive</h1>
            <p style="margin:0;font-size:13px;color:#dbeafe;">Autonomous AI Radar • {html.escape(now_ist)}</p>
          </div>

          {note_banner}
          {"".join(cards_html)}

          <p style="text-align:center;font-size:12px;color:#6b7280;margin-top:12px;">
            Generated automatically by your GitHub Trending AI Agent • Powered by GitHub API + Gemini
          </p>
        </div>
      </body>
    </html>
    """

    return "\n".join(plain_lines), full_html


def send_email(subject, plain_body, html_body):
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

    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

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
                "Gmail login reject ho gaya! SENDER_EMAIL aur 16-letter APP_PASSWORD check karo."
            ) from e
        except Exception as e:
            print(f"⚠️ Port {port} fail hua: {type(e).__name__}: {e}")
            last_err = e

    raise RuntimeError(f"Gmail SMTP dono ports (587, 465) par fail hua: {last_err}")


def run_agent():
    check_config()
    models = get_gemini_models()

    seen_repos = load_seen_repos()
    repos = get_fastest_trending_repos(seen_repos, limit=3)

    if not repos:
        print("Koi nayi fast trending repo nahi mili.")
        return

    enriched_repos = []
    for index, repo in enumerate(repos, 1):
        full_name = repo["full_name"]
        print(f"🔎 ({index}/{len(repos)}) Deep metadata fetch kar raha hoon: {full_name}...")
        enriched_repos.append(enrich_repo(repo))

    analysis_map, ai_note = generate_ai_analysis(enriched_repos, models)

    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    plain_body, html_body = build_email_content(enriched_repos, analysis_map, ai_note, now_ist)

    print("📧 Rich HTML Deep-Dive report Gmail par bhej raha hoon...")
    send_email(f"🚀 GitHub Deep-Dive Report ({now_ist})", plain_body, html_body)

    seen_repos.update(r["full_name"] for r in enriched_repos)
    save_seen_repos(seen_repos)
    print("✅ Done! Report bhej di gayi aur seen_repos.json update ho gayi.")


if __name__ == "__main__":
    run_agent()
