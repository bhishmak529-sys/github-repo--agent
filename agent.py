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
import yaml
from dotenv import load_dotenv

sys.stdout.reconfigure(line_buffering=True)
load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))
CONFIG_FILE = "config.yaml"
SEEN_FILE = "seen_repos.json"

DEFAULT_CONFIG = {
    "report_count": 3,
    "candidate_pool_size": 15,
    "min_stars": 100,
    "interests": [
        "AI & Machine Learning",
        "AI Agents & LLMs",
        "Python Tools & Automation",
        "Developer Productivity & CLI Tools",
        "Web Development",
    ],
    "preferred_languages": ["Python", "TypeScript", "JavaScript", "C++", "Rust"],
    "exclude_keywords": [
        "awesome-",
        "roadmap",
        "interview-questions",
        "free-programming-books",
        "cheatsheet",
    ],
    "report_language": "Hinglish",
}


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


def load_config():
    config = dict(DEFAULT_CONFIG)
    if not os.path.exists(CONFIG_FILE):
        print("⚠️ config.yaml nahi mili, default settings use kar raha hoon.")
        return config
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            user_cfg = yaml.safe_load(f) or {}
        if isinstance(user_cfg, dict):
            for key, default_val in DEFAULT_CONFIG.items():
                if key in user_cfg and user_cfg[key] is not None:
                    config[key] = user_cfg[key]
        print(
            f"⚙️ Config loaded -> report_count={config['report_count']}, "
            f"pool={config['candidate_pool_size']}, min_stars={config['min_stars']}, "
            f"interests={len(config['interests'])}"
        )
    except Exception as e:
        print(f"⚠️ config.yaml read error ({e}), default settings use kar raha hoon.")
    return config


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


def is_excluded(repo, exclude_keywords):
    if not exclude_keywords:
        return False
    haystack = (
        f"{repo.get('full_name', '')} "
        f"{repo.get('description') or ''} "
        f"{' '.join(repo.get('topics') or [])}"
    ).lower()
    return any(str(kw).lower().strip() in haystack for kw in exclude_keywords if str(kw).strip())


def scrape_fast_trending(since="daily"):
    url = f"https://github.com/trending?since={since}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; GitHubTrendingAgent/4.0)"}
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


def get_candidate_repos(seen_repos, config):
    pool_size = max(int(config["candidate_pool_size"]), int(config["report_count"]) + 2)
    min_stars = int(config["min_stars"])
    exclude_keywords = config.get("exclude_keywords") or []

    candidates = []
    seen_names = set()

    for period in ("daily", "weekly"):
        label = "today" if period == "daily" else "this week"
        print(f"🚀 Fastest {period} trending repos scan kar raha hoon...")
        scraped = scrape_fast_trending(since=period)

        for item in scraped:
            full_name = item["full_name"]
            if full_name in seen_repos or full_name in seen_names:
                continue

            details = get_repo_details(full_name)
            if not details:
                continue

            if details.get("stargazers_count", 0) < min_stars:
                continue
            if is_excluded(details, exclude_keywords):
                print(f"🚫 Excluded by filter: {full_name}")
                continue

            gained = item["stars_gained"]
            details["_stars_gained"] = gained
            details["_velocity"] = (
                f"🔥 +{gained:,} stars {label}"
                if gained > 0
                else f"🔥 Trending {period.capitalize()}"
            )
            candidates.append(details)
            seen_names.add(full_name)

            if len(candidates) >= pool_size:
                return candidates

    # Fallback: pichle 5 din ki viral new repos agar pool chhota pad jaaye
    if len(candidates) < pool_size:
        print("⚡ Fallback: Last 5 days ki fastest-growing viral repos fetch kar raha hoon...")
        last_5_days = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
        params = {
            "q": f"created:>{last_5_days} stars:>={min_stars}",
            "sort": "stars",
            "order": "desc",
            "per_page": 25,
        }
        try:
            res = requests.get(
                "https://api.github.com/search/repositories",
                headers=github_headers(),
                params=params,
                timeout=25,
            )
            if res.status_code == 200:
                for repo in res.json().get("items", []):
                    full_name = repo.get("full_name")
                    if (
                        not full_name
                        or full_name in seen_repos
                        or full_name in seen_names
                        or is_excluded(repo, exclude_keywords)
                    ):
                        continue
                    repo["_stars_gained"] = repo.get("stargazers_count", 0)
                    repo["_velocity"] = "⚡ Viral New Repo (Last 5 Days)"
                    candidates.append(repo)
                    seen_names.add(full_name)
                    if len(candidates) >= pool_size:
                        break
        except Exception as e:
            print(f"⚠️ Fallback Search API error: {e}")

    return candidates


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


def call_gemini_json(prompt, models, temperature=0.3, timeout=45):
    if not GEMINI_API_KEY:
        return None, "GEMINI_API_KEY secret missing hai."

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": temperature,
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
            res = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if res.status_code == 200:
                candidates = res.json().get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    raw_text = "".join(p.get("text", "") for p in parts).strip()
                    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.DOTALL).strip()
                    parsed = json.loads(cleaned)
                    return (parsed, model_name), None
            elif res.status_code == 429:
                print(f"⚠️ {model_name}: Quota exceeded (429)")
                last_error = "Gemini API ka free quota abhi limit par hai."
            else:
                print(f"⚠️ {model_name} HTTP {res.status_code}: {res.text[:200]}")
                last_error = f"Gemini API error ({res.status_code})."
        except Exception as e:
            print(f"⚠️ {model_name} error: {e}")
        time.sleep(2)

    return None, last_error


def local_fallback_judge(candidates, config):
    """Agar Gemini Judge unavailable ho, toh keyword + language + velocity se best repos select karo."""
    interests_tokens = set()
    for phrase in config.get("interests") or []:
        for word in re.findall(r"[a-z0-9+#]+", str(phrase).lower()):
            if len(word) >= 2:
                interests_tokens.add(word)

    pref_langs = {str(lang).lower() for lang in (config.get("preferred_languages") or [])}

    scored = []
    for repo in candidates:
        text = (
            f"{repo.get('full_name', '')} "
            f"{repo.get('description') or ''} "
            f"{' '.join(repo.get('topics') or [])}"
        ).lower()
        lang = (repo.get("language") or "").lower()

        matches = sum(1 for tok in interests_tokens if tok in text)
        lang_bonus = 2 if lang in pref_langs else 0
        vel_bonus = min(repo.get("_stars_gained", 0) / 500.0, 3.0)
        score = min(6.0 + matches * 0.7 + lang_bonus * 0.5 + vel_bonus * 0.5, 9.5)

        repo["_judge_score"] = f"{score:.1f}/10"
        repo["_matched_interest"] = repo.get("language") or "Trending Tech"
        repo["_judge_verdict"] = "Fast trending velocity aur tumhare configured interests/languages ke match ke basis par select hui."
        scored.append((score, repo))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [repo for _, repo in scored[: int(config["report_count"])]]


def judge_candidates(candidates, config, models):
    target_count = int(config["report_count"])
    if len(candidates) <= target_count:
        for repo in candidates:
            repo["_judge_score"] = "8.5/10"
            repo["_matched_interest"] = repo.get("language") or "Fast Trending"
            repo["_judge_verdict"] = "Top trending candidate pool mein directly qualify hui."
        return candidates

    print(f"🧠 Stage 1: AI Judge {len(candidates)} trending repos ko evaluate kar raha hoon...")

    compact_list = []
    candidate_map = {}
    for idx, r in enumerate(candidates, 1):
        candidate_map[r["full_name"].lower()] = r
        compact_list.append(
            f"{idx}. {r['full_name']} | {r['_velocity']} | Stars: {r.get('stargazers_count', 0):,} | "
            f"Lang: {r.get('language') or 'N/A'} | Topics: {', '.join((r.get('topics') or [])[:5]) or 'None'} | "
            f"Desc: {(r.get('description') or 'N/A')[:180]}"
        )

    lang_pref = config.get("report_language") or "Hinglish"
    prompt = (
        f"Tum ek strict Senior Tech Judge ho. Neeche {len(candidates)} fast-trending GitHub repositories di gayi hain.\n\n"
        f"USER KE INTERESTS: {', '.join(config.get('interests') or [])}\n"
        f"PREFERRED LANGUAGES: {', '.join(config.get('preferred_languages') or [])}\n\n"
        f"TASK:\n"
        f"Inmein se EXACT TOP {target_count} sabse valuable, practical aur genuine engineering repositories select karo.\n"
        f"Rules:\n"
        f"- Real usable code, frameworks, tools, aur AI/dev projects ko high score do.\n"
        f"- Pure hype, empty wrappers, curated lists, ya sirf notes/tutorials wali repos ko reject karo.\n"
        f"- User ke interests aur preferred languages ke saath strong relevance dekho.\n\n"
        f"Sirf ek valid JSON array return karo (sorted highest score first) with EXACT {target_count} items:\n"
        "[\n"
        "  {\n"
        '    "full_name": "exact owner/repo from list",\n'
        '    "judge_score": 9.2,\n'
        '    "matched_interest": "Short tag (e.g. AI Agents & LLMs)",\n'
        f'    "judge_verdict": "1-2 crisp lines in {lang_pref} explaining why this beat the other trending repos."\n'
        "  }\n"
        "]\n\n"
        "CANDIDATES:\n" + "\n".join(compact_list)
    )

    result, err = call_gemini_json(prompt, models, temperature=0.2, timeout=35)
    if not result:
        print(f"⚠️ AI Judge fallback active ({err})")
        return local_fallback_judge(candidates, config)

    parsed, used_model = result
    if isinstance(parsed, dict):
        for key in ("winners", "repositories", "selected", "repos"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break

    winners = []
    chosen_keys = set()
    if isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, dict):
                continue
            key = str(item.get("full_name", "")).strip().lower()
            if key in candidate_map and key not in chosen_keys:
                repo = candidate_map[key]
                raw_score = item.get("judge_score", 8.5)
                try:
                    score_str = f"{float(raw_score):.1f}/10"
                except Exception:
                    score_str = str(raw_score)
                repo["_judge_score"] = score_str
                repo["_matched_interest"] = str(item.get("matched_interest") or repo.get("language") or "Top Pick").strip()
                repo["_judge_verdict"] = str(item.get("judge_verdict") or "High engineering value aur strong trend momentum.").strip()
                winners.append(repo)
                chosen_keys.add(key)
                if len(winners) == target_count:
                    break

    if winners:
        print(f"🏆 AI Judge ({used_model}) selected: {[w['full_name'] for w in winners]}")

    # Agar AI Judge ne kam repos return ki hon toh fallback se slots complete karo
    if len(winners) < target_count:
        remaining = [r for r in candidates if r["full_name"].lower() not in chosen_keys]
        extras = local_fallback_judge(remaining, config)
        for ex in extras:
            winners.append(ex)
            if len(winners) == target_count:
                break

    return winners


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
        "judge_score": repo.get("_judge_score", "N/A"),
        "matched_interest": repo.get("_matched_interest", "Top Pick"),
        "judge_verdict": repo.get("_judge_verdict", "Selected for high relevance and fast momentum."),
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


def normalize_field(value, default="N/A"):
    if not value:
        return default
    if isinstance(value, list):
        return "\n".join(f"- {str(v).strip()}" for v in value if str(v).strip())
    return str(value).strip()


def generate_ai_analysis(enriched_repos, config, models):
    print("📝 Stage 2: Selected winners ka deep technical analysis generate kar raha hoon...")
    lang_pref = config.get("report_language") or "Hinglish"

    repo_blocks = []
    for idx, r in enumerate(enriched_repos, 1):
        repo_blocks.append(
            f"### Repo {idx}\n"
            f"full_name: {r['full_name']}\n"
            f"velocity: {r['velocity']} | judge_score: {r['judge_score']} | matched_interest: {r['matched_interest']}\n"
            f"stars: {r['stars']} | forks: {r['forks']} | contributors: {r['contributors']} | open_issues: {r['open_issues']}\n"
            f"languages: {r['languages_breakdown']}\n"
            f"license: {r['license']} | created: {r['created_at']} | updated: {r['updated_at']}\n"
            f"topics: {', '.join(r['topics']) or 'None'}\n"
            f"description: {r['description']}\n"
            f"top_level_files: {r['structure']}\n"
            f"readme:\n{r['readme']}\n"
        )

    prompt = (
        f"Tum ek senior software engineer aur tech analyst ho. Neeche di gayi GitHub repositories ka deep analysis "
        f"simple, clear {lang_pref} mein karo.\n"
        "Sirf ek valid JSON array return karo (koi extra text nahi). Har repository ke liye EXACT yeh keys honi chahiye:\n"
        "[\n"
        "  {\n"
        '    "full_name": "exact owner/repo",\n'
        '    "what_it_does": "3-4 lines mein clear batao ki iss code se actual mein kya hota hai aur yeh kaunsi problem solve karta hai.",\n'
        '    "why_trending": "2-3 lines mein batao ki developers isko itni tezi se star kyun kar rahe hain.",\n'
        '    "tech_and_architecture": "Languages aur top-level files dekh kar batao ki tech stack, frameworks aur project structure kaisa hai.",\n'
        '    "difficulty_level": "Beginner / Intermediate / Advanced (1-line reason)",\n'
        '    "pros_and_cons": "Markdown bullets mein 2-3 main strengths aur 1-2 limitations.",\n'
        '    "use_case_and_idea": "Developers isse real life mein kahan use kar sakte hain + ek practical mini-project idea jo isse banaya ja sake.",\n'
        '    "quick_start": "Markdown bullets ya short commands mein setup/use karne ke basic steps."\n'
        "  }\n"
        "]\n\n"
        + "\n---\n".join(repo_blocks)
    )

    result, err = call_gemini_json(prompt, models, temperature=0.4, timeout=45)
    if not result:
        return {}, f"{err} Isliye GitHub metadata bheja gaya hai."

    parsed, used_model = result
    if isinstance(parsed, dict) and "repositories" in parsed:
        parsed = parsed["repositories"]

    analysis_map = {}
    if isinstance(parsed, list):
        for idx, item in enumerate(parsed):
            if not isinstance(item, dict):
                continue
            key = str(item.get("full_name", "")).strip().lower()
            if key:
                analysis_map[key] = item
            elif idx < len(enriched_repos):
                analysis_map[enriched_repos[idx]["full_name"].lower()] = item

    if analysis_map:
        print(f"✅ Deep JSON analysis generated using {used_model}")
        return analysis_map, None

    return {}, "AI output parse nahi ho paaya, isliye GitHub metadata bheja gaya hai."


def md_to_html(text):
    return markdown.markdown(normalize_field(text), extensions=["fenced_code", "tables"])


def build_email_content(enriched_repos, analysis_map, ai_note, now_ist, scanned_count):
    plain_lines = [
        f"🚀 AI-Judged GitHub Deep Dive ({now_ist})",
        f"Scanned {scanned_count} fast-trending repos -> Picked Top {len(enriched_repos)}",
        "=" * 56,
        "",
    ]
    if ai_note:
        plain_lines.append(f"Note: {ai_note}\n")

    cards_html = []

    for idx, r in enumerate(enriched_repos, 1):
        ai = analysis_map.get(r["full_name"].lower(), {})
        what_it_does = normalize_field(ai.get("what_it_does"), r["description"])
        why_trending = normalize_field(ai.get("why_trending"), "High developer engagement aur fast star growth.")
        tech_arch = normalize_field(ai.get("tech_and_architecture"), f"Languages: {r['languages_breakdown']}\nFiles: {r['structure']}")
        difficulty = normalize_field(ai.get("difficulty_level"), "Intermediate")
        pros_cons = normalize_field(ai.get("pros_and_cons"), "Details README mein dekhein.")
        use_case = normalize_field(ai.get("use_case_and_idea"), "GitHub repo link par use cases check karein.")
        quick_start = normalize_field(ai.get("quick_start"), f"`git clone {r['html_url']}.git`")

        plain_lines.extend(
            [
                f"{idx}. {r['full_name']} | Judge Score: {r['judge_score']} | {r['velocity']}",
                f"Matched Interest: {r['matched_interest']}",
                f"Judge Verdict: {r['judge_verdict']}",
                f"URL: {r['html_url']}",
                f"Stars: {r['stars']} | Forks: {r['forks']} | Contributors: {r['contributors']} | Issues: {r['open_issues']}",
                f"Languages: {r['languages_breakdown']} | License: {r['license']}",
                f"Difficulty: {difficulty}",
                f"\nIss Code Se Kya Hoga:\n{what_it_does}",
                f"\nWhy Trending:\n{why_trending}",
                f"\nTech Stack & Architecture:\n{tech_arch}",
                f"\nPros & Cons:\n{pros_cons}",
                f"\nUse Case & Mini-Project Idea:\n{use_case}",
                f"\nQuick Start:\n{quick_start}",
                "\n" + "-" * 56 + "\n",
            ]
        )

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
          <div style="margin-bottom:10px;">
            <span style="display:inline-block;background:#dbeafe;color:#1e40af;font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;margin-right:6px;">
              🏆 Judge Score: {html.escape(r["judge_score"])}
            </span>
            <span style="display:inline-block;background:#fef3c7;color:#92400e;font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;margin-right:6px;">
              {html.escape(r["velocity"])}
            </span>
            <span style="display:inline-block;background:#f3e8ff;color:#6b21a8;font-size:12px;font-weight:600;padding:4px 10px;border-radius:999px;">
              🎯 {html.escape(r["matched_interest"])}
            </span>
          </div>

          <h2 style="margin:8px 0 6px 0;font-size:21px;line-height:1.3;">
            <a href="{html.escape(r["html_url"])}" style="color:#1d4ed8;text-decoration:none;">#{idx} {html.escape(r["full_name"])}</a>
          </h2>
          <p style="margin:0 0 12px 0;color:#4b5563;font-size:14px;">{html.escape(r["description"])}</p>

          <div style="background:#eff6ff;border-left:4px solid #2563eb;padding:10px 14px;border-radius:6px;margin-bottom:14px;font-size:13px;color:#1e3a8a;">
            <strong>🧠 AI Judge Verdict:</strong> {html.escape(r["judge_verdict"])}
          </div>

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
            <strong>📊 Difficulty Level:</strong> {html.escape(difficulty)}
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
          <div style="background:linear-gradient(135deg,#0f172a,#1e3a8a);color:#ffffff;padding:24px;border-radius:12px;margin-bottom:22px;">
            <h1 style="margin:0 0 6px 0;font-size:22px;">🧠 AI-Judged GitHub Trending Radar</h1>
            <p style="margin:0;font-size:13px;color:#dbeafe;">
              Scanned {scanned_count} fast-trending repos → AI Judge picked Top {len(enriched_repos)} • {html.escape(now_ist)}
            </p>
          </div>

          {note_banner}
          {"".join(cards_html)}

          <p style="text-align:center;font-size:12px;color:#6b7280;margin-top:12px;">
            Powered by 2-Stage AI Judge + config.yaml Filter • Automated via GitHub Actions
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
    config = load_config()
    models = get_gemini_models()

    seen_repos = load_seen_repos()
    candidates = get_candidate_repos(seen_repos, config)

    if not candidates:
        print("Koi nayi matching fast-trending repo nahi mili.")
        return

    winners = judge_candidates(candidates, config, models)
    time.sleep(2)

    enriched_repos = []
    for index, repo in enumerate(winners, 1):
        full_name = repo["full_name"]
        print(
            f"🔎 ({index}/{len(winners)}) Deep metadata fetch kar raha hoon: "
            f"{full_name} (Judge: {repo.get('_judge_score')})..."
        )
        enriched_repos.append(enrich_repo(repo))

    analysis_map, ai_note = generate_ai_analysis(enriched_repos, config, models)

    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    plain_body, html_body = build_email_content(
        enriched_repos, analysis_map, ai_note, now_ist, len(candidates)
    )

    print("📧 AI-Judged Deep-Dive report Gmail par bhej raha hoon...")
    send_email(f"🧠 AI-Judged GitHub Radar ({now_ist})", plain_body, html_body)

    seen_repos.update(r["full_name"] for r in enriched_repos)
    save_seen_repos(seen_repos)
    print("✅ Done! Top judged repos email ho gayi aur seen_repos.json update ho gayi.")


if __name__ == "__main__":
    run_agent()
