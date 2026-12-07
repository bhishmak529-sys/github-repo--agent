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
DOCS_DIR = "docs"
DOCS_DATA_FILE = os.path.join(DOCS_DIR, "data.json")
MAX_WEB_ARCHIVE = 150

DEFAULT_CONFIG = {
    "report_count": 3,
    "candidate_pool_size": 12,
    "min_stars": 500,
    "min_forks": 40,
    "min_watchers": 15,
    "min_contributors": 3,
    "max_inactive_days": 30,
    "require_real_code": True,
    "skip_forks": True,
    "interests": [
        "AI & Machine Learning",
        "AI Agents & LLMs",
        "Python Tools & Automation",
        "Developer Productivity & CLI Tools",
        "Web Development",
    ],
    "preferred_languages": ["Python", "TypeScript", "JavaScript", "C++", "Rust", "Go"],
    "exclude_keywords": [
        "awesome-",
        "roadmap",
        "interview-questions",
        "free-programming-books",
        "cheatsheet",
        "system-design-primer",
        "curated-list",
        "course",
        "tutorial",
        "collection",
    ],
    "report_language": "Hinglish",
}

MANIFEST_FILES = (
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "CMakeLists.txt",
    "Dockerfile",
)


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
        print("⚠️ config.yaml nahi mili, default strict settings use kar raha hoon.")
        return config
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            user_cfg = yaml.safe_load(f) or {}
        if isinstance(user_cfg, dict):
            for key in DEFAULT_CONFIG:
                if key in user_cfg and user_cfg[key] is not None:
                    config[key] = user_cfg[key]
        print(
            f"⚙️ Config loaded -> count={config['report_count']}, "
            f"stars>={config['min_stars']}, forks>={config['min_forks']}, "
            f"watchers>={config['min_watchers']}, contribs>={config['min_contributors']}"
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
    print(f"🐙 GITHUB_TOKEN present: {bool(GITHUB_TOKEN)}")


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


def github_headers(raw=False):
    headers = {
        "Accept": "application/vnd.github.v3.raw"
        if raw
        else "application/vnd.github.v3+json",
        "User-Agent": "GitHubTrendingAgent/6.0",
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


def repo_age_days(iso_str):
    if not iso_str:
        return 9999
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return max((datetime.now(timezone.utc) - dt).days, 0)
    except Exception:
        return 9999


def get_contributors_count_int(owner, repo):
    for query in ("per_page=1&anon=true", "per_page=1"):
        url = f"https://api.github.com/repos/{owner}/{repo}/contributors?{query}"
        try:
            res = requests.get(url, headers=github_headers(), timeout=15)
            if res.status_code == 200:
                link = res.headers.get("Link", "")
                match = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
                if match:
                    return int(match.group(1))
                data = res.json()
                if isinstance(data, list):
                    return len(data)
            elif res.status_code == 204:
                return 0
        except Exception:
            pass
    return 0


def is_valid_candidate(repo, config, relaxed=False):
    if repo.get("archived") or repo.get("disabled"):
        return False, "archived/disabled"
    if config.get("skip_forks", True) and repo.get("fork"):
        return False, "fork"

    min_stars = max(int(config["min_stars"]) // 2, 250) if relaxed else int(config["min_stars"])
    min_forks = max(int(config["min_forks"]) // 2, 20) if relaxed else int(config["min_forks"])
    min_watchers = max(int(config["min_watchers"]) // 2, 8) if relaxed else int(config["min_watchers"])
    max_inactive = int(config["max_inactive_days"]) * 2 if relaxed else int(config["max_inactive_days"])

    stars = repo.get("stargazers_count", 0)
    forks = repo.get("forks_count", 0)
    watchers = repo.get("subscribers_count")

    if stars < min_stars:
        return False, f"low stars ({stars} < {min_stars})"
    if forks < min_forks:
        return False, f"low forks ({forks} < {min_forks})"
    if watchers is not None and watchers < min_watchers:
        return False, f"low watchers ({watchers} < {min_watchers})"

    pushed_days = repo_age_days(repo.get("pushed_at"))
    if pushed_days > max_inactive:
        return False, f"inactive ({pushed_days}d ago)"

    primary_lang = (repo.get("language") or "").strip().lower()
    if (
        config.get("require_real_code", True)
        and primary_lang in ("", "markdown", "tex", "text")
    ):
        return False, "no real code language"

    exclude_keywords = config.get("exclude_keywords") or []
    haystack = (
        f"{repo.get('full_name', '')} "
        f"{repo.get('description') or ''} "
        f"{' '.join(repo.get('topics') or [])}"
    ).lower()
    for kw in exclude_keywords:
        token = str(kw).lower().strip()
        if token and token in haystack:
            return False, f"keyword '{token}'"

    return True, "ok"


def scrape_fast_trending(since="daily", language=""):
    lang_path = f"/{language}" if language else ""
    url = f"https://github.com/trending{lang_path}?since={since}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; GitHubTrendingAgent/6.0)"}
    try:
        res = requests.get(url, headers=headers, timeout=20)
        if res.status_code != 200:
            print(f"⚠️ Trending page ({language or 'all'}/{since}) HTTP {res.status_code}")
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
                r'([\d,]+)\s+stars\s+(?:today|this\s+week|this\s+month)',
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
        print(f"⚠️ GitHub Trending ({language or 'all'}/{since}) fetch error: {e}")
        return []


def get_repo_details(full_name):
    url = f"https://api.github.com/repos/{full_name}"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            return res.json()
        print(f"⚠️ Repo details HTTP {res.status_code} ({full_name})")
    except Exception as e:
        print(f"⚠️ Repo details fetch error ({full_name}): {e}")
    return None


def compute_quality_rank(repo):
    stars = repo.get("stargazers_count", 0)
    forks = repo.get("forks_count", 0)
    watchers = repo.get("subscribers_count", 0)
    contribs = repo.get("_contributors_int", 0)
    gained = repo.get("_stars_gained", 0)
    return (
        min(gained, 5000) * 2.5
        + min(stars, 50000) * 0.12
        + min(forks, 10000) * 0.6
        + min(watchers, 2000) * 3.0
        + min(contribs, 300) * 10.0
    )


def validate_and_attach_metrics(details, config, velocity_label, stars_gained, relaxed=False):
    ok, reason = is_valid_candidate(details, config, relaxed=relaxed)
    if not ok:
        print(f"🚫 Skipped {details.get('full_name')} ({reason})")
        return None

    owner = details["owner"]["login"]
    name = details["name"]
    contribs = get_contributors_count_int(owner, name)
    min_contribs = max(int(config["min_contributors"]) - 1, 2) if relaxed else int(config["min_contributors"])
    if contribs < min_contribs:
        print(f"🚫 Skipped {details['full_name']} (low contributors: {contribs} < {min_contribs})")
        return None

    details["_contributors_int"] = contribs
    details["_watchers_int"] = details.get("subscribers_count", 0)
    details["_stars_gained"] = stars_gained
    details["_velocity"] = velocity_label
    details["_quality_rank"] = compute_quality_rank(details)
    return details


def search_high_quality_repos(query, seen_repos, seen_names, config, velocity_label, limit_needed, max_pages=2, relaxed=False):
    found = []
    for page in range(1, max_pages + 1):
        params = {
            "q": query,
            "sort": "stars",
            "order": "desc",
            "per_page": 25,
            "page": page,
        }
        try:
            res = requests.get(
                "https://api.github.com/search/repositories",
                headers=github_headers(),
                params=params,
                timeout=25,
            )
            if res.status_code != 200:
                print(f"⚠️ Search API HTTP {res.status_code}: {res.text[:160]}")
                break

            items = res.json().get("items", [])
            if not items:
                break

            for item in items:
                full_name = item.get("full_name")
                if not full_name or full_name in seen_repos or full_name in seen_names:
                    continue

                seen_names.add(full_name)
                # Fetch full details so subscribers_count (real watchers) is accurate
                details = get_repo_details(full_name)
                if not details:
                    continue

                validated = validate_and_attach_metrics(
                    details,
                    config,
                    velocity_label=velocity_label,
                    stars_gained=min(details.get("stargazers_count", 0) // 10, 500),
                    relaxed=relaxed,
                )
                if validated:
                    found.append(validated)
                    if len(found) >= limit_needed:
                        return found
        except Exception as e:
            print(f"⚠️ Search API error (page {page}): {e}")
            break
    return found


def get_candidate_repos(seen_repos, config):
    target_count = int(config["report_count"])
    pool_size = max(int(config["candidate_pool_size"]), target_count + 3)

    candidates = []
    seen_names = set()

    trending_sources = [
        ("daily", "", "today"),
        ("weekly", "", "this week"),
        ("daily", "python", "today (Python)"),
        ("daily", "typescript", "today (TypeScript)"),
        ("monthly", "", "this month"),
    ]

    for period, lang, label in trending_sources:
        if len(candidates) >= pool_size:
            break
        tag = f"{lang or 'all'}/{period}"
        print(f"🚀 Official GitHub Trending ({tag}) scan kar raha hoon...")
        scraped = scrape_fast_trending(since=period, language=lang)

        for item in scraped:
            full_name = item["full_name"]
            if full_name in seen_repos or full_name in seen_names:
                continue
            seen_names.add(full_name)

            details = get_repo_details(full_name)
            if not details:
                continue

            gained = item["stars_gained"]
            vel_text = (
                f"🔥 +{gained:,} stars {label}"
                if gained > 0
                else f"🔥 Trending {period.capitalize()}"
            )
            validated = validate_and_attach_metrics(
                details, config, velocity_label=vel_text, stars_gained=gained, relaxed=False
            )
            if validated:
                candidates.append(validated)
                if len(candidates) >= pool_size:
                    break

    # High-bar Search Fallbacks (sirf strong repos)
    if len(candidates) < pool_size:
        print("⚡ Fallback 1: Last 30 days ki breakout high-star repos search kar raha hoon...")
        last_30_days = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
        added = search_high_quality_repos(
            query=f"created:>{last_30_days} stars:>={max(int(config['min_stars']), 800)} forks:>={int(config['min_forks'])}",
            seen_repos=seen_repos,
            seen_names=seen_names,
            config=config,
            velocity_label="⚡ Breakout Repo (Last 30 Days)",
            limit_needed=pool_size - len(candidates),
            max_pages=2,
            relaxed=False,
        )
        candidates.extend(added)

    if len(candidates) < target_count:
        print("⭐ Fallback 2: Actively maintained high-star repos (1,500+ stars) search kar raha hoon...")
        last_14_days = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
        added = search_high_quality_repos(
            query=f"pushed:>{last_14_days} stars:>=1500 forks:>=150",
            seen_repos=seen_repos,
            seen_names=seen_names,
            config=config,
            velocity_label="⭐ High-Star Actively Maintained Repo",
            limit_needed=pool_size - len(candidates),
            max_pages=3,
            relaxed=True,
        )
        candidates.extend(added)

    # Sort best momentum + engagement repos to the top
    candidates.sort(key=lambda r: r.get("_quality_rank", 0), reverse=True)
    return candidates[:pool_size]


def get_gemini_models():
    preferred = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    if not GEMINI_API_KEY:
        return []

    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        res = requests.get(url, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=15)
        if res.status_code == 200:
            skip_words = (
                "tts",
                "image",
                "audio",
                "live",
                "embedding",
                "vision",
                "robotics",
                "computer-use",
                "1.5",
                "1.0",
            )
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
                for m in sorted(available, reverse=True):
                    if m not in ordered:
                        ordered.append(m)
                print(f"🤖 Models to try: {ordered[:3]}")
                return ordered[:3]
    except Exception as e:
        print(f"⚠️ Model list fetch error: {e}")

    return preferred


def call_gemini_json(prompt, models, temperature=0.2, timeout=45):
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
        lang_bonus = 1.0 if lang in pref_langs else 0.0
        vel_bonus = min(repo.get("_stars_gained", 0) / 400.0, 2.0)
        contrib_bonus = min(repo.get("_contributors_int", 0) / 25.0, 1.5)
        watch_bonus = min(repo.get("_watchers_int", 0) / 50.0, 1.0)
        score = min(6.2 + matches * 0.4 + lang_bonus + vel_bonus + contrib_bonus + watch_bonus, 9.6)

        repo["_judge_score"] = f"{score:.1f}/10"
        repo["_matched_interest"] = repo.get("language") or "Trending Tech"
        repo["_judge_verdict"] = (
            f"Strong community traction ({repo.get('stargazers_count', 0):,} stars, "
            f"{repo.get('_watchers_int', 0):,} watchers, {repo.get('_contributors_int', 0):,} contributors) "
            "aur tumhare tech stack match ke basis par select hui."
        )
        scored.append((score, repo))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [repo for _, repo in scored[: int(config["report_count"])]]


def judge_candidates(candidates, config, models):
    target_count = int(config["report_count"])
    if len(candidates) <= target_count:
        for repo in candidates:
            repo["_judge_score"] = "8.5/10"
            repo["_matched_interest"] = repo.get("language") or "Fast Trending"
            repo["_judge_verdict"] = "Strict star, watcher aur contributor filters pass karke qualify hui."
        return candidates

    print(f"🧠 Stage 1: AI Judge {len(candidates)} verified high-traction repos ko evaluate kar raha hoon...")

    compact_list = []
    candidate_map = {}
    for idx, r in enumerate(candidates, 1):
        candidate_map[r["full_name"].lower()] = r
        stars = max(r.get("stargazers_count", 0), 1)
        forks = r.get("forks_count", 0)
        watchers = r.get("_watchers_int", 0)
        contribs = r.get("_contributors_int", 0)
        fork_ratio = (forks / stars) * 100
        lic = (r.get("license") or {}).get("spdx_id") or "None"
        age = repo_age_days(r.get("created_at"))
        compact_list.append(
            f"{idx}. {r['full_name']} | {r['_velocity']} | Stars: {stars:,} | Forks: {forks:,} ({fork_ratio:.1f}%) | "
            f"Watchers: {watchers:,} | Contributors: {contribs:,} | Issues: {r.get('open_issues_count', 0)} | "
            f"Age: {age}d | License: {lic} | Lang: {r.get('language') or 'N/A'} | "
            f"Topics: {', '.join((r.get('topics') or [])[:6]) or 'None'} | "
            f"Desc: {(r.get('description') or 'N/A')[:220]}"
        )

    lang_pref = config.get("report_language") or "Hinglish"
    prompt = (
        f"Tum ek strict Principal Software Engineer aur Tech Judge ho. Neeche {len(candidates)} verified GitHub repositories hain.\n\n"
        f"USER INTERESTS: {', '.join(config.get('interests') or [])}\n"
        f"PREFERRED LANGUAGES: {', '.join(config.get('preferred_languages') or [])}\n\n"
        f"EVALUATION CRITERIA:\n"
        f"1. Real trending momentum (strong stars gained + high total stars, watchers, forks, and multiple active contributors).\n"
        f"2. Serious engineering substance (production tools, AI frameworks, libraries, developer infrastructure) > hype/wrappers/toys.\n"
        f"3. High relevance to User Interests & Preferred Languages.\n"
        f"4. Reject shallow, promotional, or low-engagement projects.\n\n"
        f"Sirf ek valid JSON array return karo (highest score first) with EXACT {target_count} items:\n"
        "[\n"
        "  {\n"
        '    "full_name": "exact owner/repo from list",\n'
        '    "judge_score": 9.1,\n'
        '    "matched_interest": "Exact matching category",\n'
        f'    "judge_verdict": "1-2 factual lines in {lang_pref} explaining why this beat the other repos based ONLY on the given stats."\n'
        "  }\n"
        "]\n\n"
        "CANDIDATES:\n" + "\n".join(compact_list)
    )

    result, err = call_gemini_json(prompt, models, temperature=0.15, timeout=35)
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
                repo["_judge_verdict"] = str(item.get("judge_verdict") or "Strong community traction aur engineering depth.").strip()
                winners.append(repo)
                chosen_keys.add(key)
                if len(winners) == target_count:
                    break

    if winners:
        print(f"🏆 AI Judge ({used_model}) selected: {[w['full_name'] for w in winners]}")

    if len(winners) < target_count:
        remaining = [r for r in candidates if r["full_name"].lower() not in chosen_keys]
        extras = local_fallback_judge(remaining, config)
        for ex in extras:
            winners.append(ex)
            if len(winners) == target_count:
                break

    return winners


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


def get_top_level_items(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/contents"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            items = res.json()
            if isinstance(items, list):
                return items
    except Exception:
        pass
    return []


def get_manifest_snippets(owner, repo, top_items):
    file_names = {item.get("name"): item for item in top_items if item.get("type") == "file"}
    snippets = []
    found_names = []

    for mf in MANIFEST_FILES:
        if mf in file_names:
            url = f"https://api.github.com/repos/{owner}/{repo}/contents/{mf}"
            try:
                res = requests.get(url, headers=github_headers(raw=True), timeout=15)
                if res.status_code == 200 and res.text.strip():
                    found_names.append(mf)
                    snippets.append(f"[{mf}]\n{res.text.strip()[:1200]}")
                    if len(snippets) == 2:
                        break
            except Exception:
                pass

    return found_names, ("\n\n".join(snippets) if snippets else "No standard dependency file found at repo root.")


def get_recent_commits(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/commits?per_page=5"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            commits = res.json()
            if isinstance(commits, list) and commits:
                lines = []
                for c in commits[:5]:
                    msg = ((c.get("commit") or {}).get("message") or "").splitlines()[0].strip()
                    date_raw = ((c.get("commit") or {}).get("author") or {}).get("date", "")
                    if msg:
                        lines.append(f"- {format_date(date_raw)}: {msg[:110]}")
                return "\n".join(lines) if lines else "No recent commit messages."
    except Exception:
        pass
    return "Unavailable"


def get_latest_release(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    try:
        res = requests.get(url, headers=github_headers(), timeout=15)
        if res.status_code == 200:
            data = res.json()
            tag = data.get("tag_name") or data.get("name")
            pub = format_date(data.get("published_at"))
            if tag:
                return f"{tag} ({pub})"
    except Exception:
        pass
    return "No official release yet"


def clean_readme(raw_text, max_chars=4500):
    if not raw_text:
        return "README available nahi hai."
    text = re.sub(r"<!--.*?-->", "", raw_text, flags=re.DOTALL)
    text = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"<img\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:p|div|center|align|a|picture|source|br)[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    cleaned = text.strip()
    return cleaned[:max_chars] if cleaned else raw_text[:max_chars]


def get_readme(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    try:
        res = requests.get(url, headers=github_headers(raw=True), timeout=25)
        if res.status_code == 200:
            return clean_readme(res.text, max_chars=4500)
    except Exception:
        pass
    return "README available nahi hai."


def compute_engineering_health(repo, top_items, manifest_files, latest_release):
    checks = []
    score = 0
    names_lower = {str(i.get("name", "")).lower() for i in top_items}

    if repo.get("license"):
        score += 2
        checks.append("License ✓")
    if manifest_files:
        score += 3
        checks.append(f"Deps ({', '.join(manifest_files)}) ✓")
    if any(n in names_lower for n in ("tests", "test", "__tests__", "spec")):
        score += 2
        checks.append("Tests ✓")
    if ".github" in names_lower or "dockerfile" in names_lower:
        score += 1.5
        checks.append("CI/Docker ✓")
    if latest_release != "No official release yet":
        score += 1.5
        checks.append("Releases ✓")

    pushed_age = repo_age_days(repo.get("pushed_at"))
    if pushed_age <= 14:
        checks.append("Actively Maintained ✓")

    final_score = min(round(score, 1), 10.0)
    summary = " • ".join(checks) if checks else "Basic repo structure"
    return f"{final_score}/10 ({summary})"


def enrich_repo(repo):
    owner = repo["owner"]["login"]
    name = repo["name"]
    license_info = repo.get("license") or {}
    homepage = (repo.get("homepage") or "").strip()
    if homepage and not homepage.startswith(("http://", "https://")):
        homepage = ""

    top_items = get_top_level_items(owner, name)
    structure_names = [
        f"{item['name']}/" if item.get("type") == "dir" else item["name"]
        for item in top_items[:25]
        if "name" in item
    ]
    manifest_files, manifest_text = get_manifest_snippets(owner, name, top_items)
    latest_release = get_latest_release(owner, name)
    recent_commits = get_recent_commits(owner, name)
    health_badge = compute_engineering_health(repo, top_items, manifest_files, latest_release)

    contribs_int = repo.get("_contributors_int")
    if contribs_int is None:
        contribs_int = get_contributors_count_int(owner, name)
    watchers_int = repo.get("_watchers_int", repo.get("subscribers_count", 0))

    return {
        "full_name": repo["full_name"],
        "repo_name": name,
        "html_url": repo["html_url"],
        "homepage": homepage,
        "description": repo.get("description") or "No description provided.",
        "velocity": repo.get("_velocity", "🔥 Fast Trending"),
        "judge_score": repo.get("_judge_score", "N/A"),
        "matched_interest": repo.get("_matched_interest", "Top Pick"),
        "judge_verdict": repo.get("_judge_verdict", "Selected for high relevance and fast momentum."),
        "health_badge": health_badge,
        "latest_release": latest_release,
        "manifest_files": ", ".join(manifest_files) if manifest_files else "None detected at root",
        "manifest_text": manifest_text,
        "recent_commits": recent_commits,
        "stars": f"{repo.get('stargazers_count', 0):,}",
        "forks": f"{repo.get('forks_count', 0):,}",
        "watchers": f"{watchers_int:,}",
        "open_issues": f"{repo.get('open_issues_count', 0):,}",
        "contributors": f"{contribs_int:,}" if contribs_int else "N/A",
        "primary_language": repo.get("language") or "N/A",
        "languages_breakdown": get_languages_breakdown(owner, name, repo.get("language")),
        "license": license_info.get("spdx_id") or license_info.get("name") or "No License",
        "created_at": format_date(repo.get("created_at")),
        "updated_at": format_date(repo.get("pushed_at")),
        "topics": (repo.get("topics") or [])[:6],
        "structure": ", ".join(structure_names) if structure_names else "Structure unavailable",
        "readme": get_readme(owner, name),
    }


def normalize_field(value, default="N/A"):
    if not value:
        return default
    if isinstance(value, list):
        return "\n".join(f"- {str(v).strip()}" for v in value if str(v).strip())
    return str(value).strip()


def generate_ai_analysis(enriched_repos, config, models):
    print("📝 Stage 2: Dependency files, commits aur clean README se grounded analysis bana raha hoon...")
    lang_pref = config.get("report_language") or "Hinglish"

    repo_blocks = []
    for idx, r in enumerate(enriched_repos, 1):
        repo_blocks.append(
            f"### Repo {idx}\n"
            f"full_name: {r['full_name']}\n"
            f"velocity: {r['velocity']} | judge_score: {r['judge_score']} | health: {r['health_badge']}\n"
            f"stars: {r['stars']} | forks: {r['forks']} | watchers: {r['watchers']} | contributors: {r['contributors']} | open_issues: {r['open_issues']}\n"
            f"languages: {r['languages_breakdown']} | release: {r['latest_release']}\n"
            f"license: {r['license']} | created: {r['created_at']} | updated: {r['updated_at']}\n"
            f"topics: {', '.join(r['topics']) or 'None'}\n"
            f"description: {r['description']}\n"
            f"top_level_files: {r['structure']}\n"
            f"dependency_manifests:\n{r['manifest_text']}\n"
            f"recent_commits:\n{r['recent_commits']}\n"
            f"cleaned_readme:\n{r['readme']}\n"
        )

    prompt = (
        f"Tum ek strict Principal Software Engineer ho. Neeche di gayi GitHub repositories ka factual aur grounded analysis "
        f"clear {lang_pref} mein karo.\n\n"
        "STRICT ANTI-HALLUCINATION RULES:\n"
        "- Sirf neeche diye gaye README, dependency_manifests, top_level_files, aur recent_commits mein jo facts hain wahi likho.\n"
        "- Koi bhi library, framework, benchmark, ya install command apni taraf se invent/guess mat karo.\n"
        "- Agar exact install/run command README ya manifest mein nahi mila, toh seedha likho: 'Exact command README mein mention nahi hai—repo open karke setup docs check karein.'\n"
        "- Recent commits se batao ki abhi repo mein kaunse fresh updates ya fixes chal rahe hain.\n\n"
        "Sirf ek valid JSON array return karo (koi extra text nahi). Har repository ke liye EXACT yeh keys honi chahiye:\n"
        "[\n"
        "  {\n"
        '    "full_name": "exact owner/repo",\n'
        '    "what_it_does": "3-4 crisp lines mein exact batao iss code se kya hota hai aur yeh kaunsi concrete problem solve karta hai.",\n'
        '    "why_trending_and_activity": "2-3 lines mein batao yeh abhi trend kyun ho raha hai aur recent commits se kya fresh development dikh rahi hai.",\n'
        '    "verified_tech_stack": "Sirf dependency_manifests, languages aur folder structure se verify kiye gaye actual libraries, tools aur architecture likho.",\n'
        '    "difficulty_level": "Beginner / Intermediate / Advanced (1-line factual reason)",\n'
        '    "pros_and_cons": "Markdown bullets mein 2-3 verified strengths aur 1-2 real limitations.",\n'
        '    "use_case_and_idea": "Real-world use case + 1 practical mini-project idea jo tum isse build kar sakte ho.",\n'
        '    "quick_start": "Sirf README se verified exact install/run commands ya steps (Markdown bullets mein)."\n'
        "  }\n"
        "]\n\n"
        + "\n---\n".join(repo_blocks)
    )

    result, err = call_gemini_json(prompt, models, temperature=0.2, timeout=55)
    if not result:
        return {}, f"{err} Isliye verified GitHub metadata bheja gaya hai."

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
        print(f"✅ Grounded precision analysis generated using {used_model}")
        return analysis_map, None

    return {}, "AI output parse nahi ho paaya, isliye verified GitHub metadata bheja gaya hai."


def md_to_html(text):
    return markdown.markdown(normalize_field(text), extensions=["fenced_code", "tables"])


def build_email_content(enriched_repos, analysis_map, ai_note, now_ist, scanned_count):
    plain_lines = [
        f"🎯 Precision GitHub Trending Radar ({now_ist})",
        f"Verified {scanned_count} high-traction repos -> Picked Top {len(enriched_repos)}",
        "=" * 58,
        "",
    ]
    if ai_note:
        plain_lines.append(f"Note: {ai_note}\n")

    cards_html = []

    for idx, r in enumerate(enriched_repos, 1):
        ai = analysis_map.get(r["full_name"].lower(), {})
        what_it_does = normalize_field(ai.get("what_it_does"), r["description"])
        why_trending = normalize_field(ai.get("why_trending_and_activity"), f"Recent commits:\n{r['recent_commits']}")
        tech_stack = normalize_field(
            ai.get("verified_tech_stack"),
            f"Languages: {r['languages_breakdown']}\nManifests: {r['manifest_files']}\nFiles: {r['structure']}",
        )
        difficulty = normalize_field(ai.get("difficulty_level"), "Intermediate")
        pros_cons = normalize_field(ai.get("pros_and_cons"), "Details README mein dekhein.")
        use_case = normalize_field(ai.get("use_case_and_idea"), "GitHub repo link par use cases check karein.")
        quick_start = normalize_field(ai.get("quick_start"), f"`git clone {r['html_url']}.git`")

        plain_lines.extend(
            [
                f"{idx}. {r['full_name']} | Judge: {r['judge_score']} | {r['velocity']}",
                f"Health Check: {r['health_badge']}",
                f"Judge Verdict: {r['judge_verdict']}",
                f"URL: {r['html_url']}",
                f"Stars: {r['stars']} | Forks: {r['forks']} | Watchers: {r['watchers']} | Contributors: {r['contributors']} | Issues: {r['open_issues']}",
                f"Languages: {r['languages_breakdown']} | Release: {r['latest_release']} | License: {r['license']}",
                f"Manifest Files: {r['manifest_files']} | Difficulty: {difficulty}",
                f"\nIss Code Se Kya Hoga:\n{what_it_does}",
                f"\nWhy Trending & Recent Activity:\n{why_trending}",
                f"\nVerified Tech Stack & Architecture:\n{tech_stack}",
                f"\nPros & Cons:\n{pros_cons}",
                f"\nUse Case & Mini-Project Idea:\n{use_case}",
                f"\nVerified Quick Start:\n{quick_start}",
                "\n" + "-" * 58 + "\n",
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
              🏆 Judge: {html.escape(r["judge_score"])}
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

          <div style="background:#eff6ff;border-left:4px solid #2563eb;padding:10px 14px;border-radius:6px;margin-bottom:10px;font-size:13px;color:#1e3a8a;">
            <strong>🧠 AI Judge Verdict:</strong> {html.escape(r["judge_verdict"])}
          </div>

          <div style="background:#f0fdf4;border-left:4px solid #16a34a;padding:10px 14px;border-radius:6px;margin-bottom:14px;font-size:13px;color:#166534;">
            <strong>🩺 Engineering Health:</strong> {html.escape(r["health_badge"])}
          </div>

          {topics_html}

          <table width="100%" cellpadding="8" cellspacing="0" style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;margin-bottom:14px;font-size:13px;border-collapse:collapse;">
            <tr>
              <td style="border-bottom:1px solid #e5e7eb;width:33%;"><strong>⭐ Stars:</strong> {html.escape(r["stars"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;width:33%;"><strong>👀 Watchers:</strong> {html.escape(r["watchers"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;width:34%;"><strong>🍴 Forks:</strong> {html.escape(r["forks"])}</td>
            </tr>
            <tr>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>👥 Contributors:</strong> {html.escape(r["contributors"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>⚖️ License:</strong> {html.escape(r["license"])}</td>
              <td style="border-bottom:1px solid #e5e7eb;"><strong>🏷️ Release:</strong> {html.escape(r["latest_release"])}</td>
            </tr>
            <tr>
              <td colspan="3" style="border-bottom:1px solid #e5e7eb;"><strong>💻 Languages:</strong> {html.escape(r["languages_breakdown"])}</td>
            </tr>
            <tr>
              <td colspan="3"><strong>🐞 Issues:</strong> {html.escape(r["open_issues"])} &nbsp;|&nbsp; <strong>📦 Manifests:</strong> {html.escape(r["manifest_files"])} &nbsp;|&nbsp; <strong>🕒 Updated:</strong> {html.escape(r["updated_at"])}</td>
            </tr>
          </table>

          <div style="background:#ecfdf5;border-left:4px solid #10b981;padding:10px 14px;border-radius:6px;margin-bottom:16px;font-size:13px;color:#065f46;">
            <strong>📊 Difficulty Level:</strong> {html.escape(difficulty)}
          </div>

          <div style="font-size:14px;color:#1f2937;line-height:1.65;">
            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">💡 Iss Code Se Kya Hoga?</h3>
            {md_to_html(what_it_does)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🔥 Fast Trend &amp; Recent Activity</h3>
            {md_to_html(why_trending)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🛠️ Verified Tech Stack &amp; Architecture</h3>
            {md_to_html(tech_stack)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">⚖️ Pros &amp; Cons</h3>
            {md_to_html(pros_cons)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">🚀 Use Case &amp; Mini-Project Idea</h3>
            {md_to_html(use_case)}

            <h3 style="margin:14px 0 4px 0;font-size:15px;color:#111827;">⚡ Verified Quick Start</h3>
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
            <h1 style="margin:0 0 6px 0;font-size:22px;">🎯 Precision GitHub Trending Radar</h1>
            <p style="margin:0;font-size:13px;color:#dbeafe;">
              Verified {scanned_count} high-traction repos → AI Judge picked Top {len(enriched_repos)} • {html.escape(now_ist)}
            </p>
          </div>

          {note_banner}
          {"".join(cards_html)}

          <p style="text-align:center;font-size:12px;color:#6b7280;margin-top:12px;">
            Live Dashboard: <a href="https://bhishmak529-sys.github.io/github-repo--agent/" style="color:#1d4ed8;">bhishmak529-sys.github.io/github-repo--agent</a>
          </p>
        </div>
      </body>
    </html>
    """

    return "\n".join(plain_lines), full_html


def update_website_data(enriched_repos, analysis_map, now_ist):
    os.makedirs(DOCS_DIR, exist_ok=True)
    existing_repos = []
    if os.path.exists(DOCS_DATA_FILE):
        try:
            with open(DOCS_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("repos"), list):
                    existing_repos = data["repos"]
        except Exception as e:
            print(f"⚠️ Existing docs/data.json read error ({e}), naya archive bana raha hoon.")

    new_entries = []
    for r in enriched_repos:
        ai = analysis_map.get(r["full_name"].lower(), {})
        new_entries.append(
            {
                "full_name": r["full_name"],
                "repo_name": r["repo_name"],
                "html_url": r["html_url"],
                "homepage": r["homepage"],
                "description": r["description"],
                "velocity": r["velocity"],
                "judge_score": r["judge_score"],
                "matched_interest": r["matched_interest"],
                "judge_verdict": r["judge_verdict"],
                "health_badge": r["health_badge"],
                "latest_release": r["latest_release"],
                "manifest_files": r["manifest_files"],
                "stars": r["stars"],
                "forks": r["forks"],
                "watchers": r["watchers"],
                "open_issues": r["open_issues"],
                "contributors": r["contributors"],
                "primary_language": r["primary_language"],
                "languages_breakdown": r["languages_breakdown"],
                "license": r["license"],
                "topics": r["topics"],
                "discovered_at": now_ist,
                "what_it_does": normalize_field(ai.get("what_it_does"), r["description"]),
                "why_trending_and_activity": normalize_field(
                    ai.get("why_trending_and_activity"),
                    f"Recent commits:\n{r['recent_commits']}",
                ),
                "verified_tech_stack": normalize_field(
                    ai.get("verified_tech_stack"),
                    f"Languages: {r['languages_breakdown']} | Manifests: {r['manifest_files']}",
                ),
                "difficulty_level": normalize_field(ai.get("difficulty_level"), "Intermediate"),
                "pros_and_cons": normalize_field(ai.get("pros_and_cons"), "Details README mein dekhein."),
                "use_case_and_idea": normalize_field(
                    ai.get("use_case_and_idea"), "GitHub repo link par use cases check karein."
                ),
                "quick_start": normalize_field(ai.get("quick_start"), f"git clone {r['html_url']}.git"),
            }
        )

    merged = []
    seen_keys = set()
    for item in new_entries + existing_repos:
        key = str(item.get("full_name", "")).strip().lower()
        if key and key not in seen_keys:
            merged.append(item)
            seen_keys.add(key)

    payload = {
        "last_updated": now_ist,
        "total_repos": len(merged[:MAX_WEB_ARCHIVE]),
        "repos": merged[:MAX_WEB_ARCHIVE],
    }
    with open(DOCS_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"🌐 Website data updated: {DOCS_DATA_FILE} ({payload['total_repos']} repos archived)")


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
    print(f"📚 Already seen repos count: {len(seen_repos)}")

    candidates = get_candidate_repos(seen_repos, config)
    print(f"✅ High-traction candidate pool ready: {len(candidates)} repos")

    if not candidates:
        raise RuntimeError(
            "Koi bhi strict quality candidate repo nahi mili! config.yaml thresholds ya GitHub API check karo."
        )

    winners = judge_candidates(candidates, config, models)
    time.sleep(2)

    enriched_repos = []
    for index, repo in enumerate(winners, 1):
        full_name = repo["full_name"]
        print(
            f"🔎 ({index}/{len(winners)}) Inspecting manifests, commits & README: "
            f"{full_name} (Judge: {repo.get('_judge_score')}, Stars: {repo.get('stargazers_count', 0):,}, "
            f"Watchers: {repo.get('_watchers_int', 0):,}, Contribs: {repo.get('_contributors_int', 0):,})..."
        )
        enriched_repos.append(enrich_repo(repo))

    analysis_map, ai_note = generate_ai_analysis(enriched_repos, config, models)

    now_ist = datetime.now(IST).strftime("%d %b, %I:%M %p IST")
    plain_body, html_body = build_email_content(
        enriched_repos, analysis_map, ai_note, now_ist, len(candidates)
    )

    top_name = enriched_repos[0]["repo_name"]
    extra = len(enriched_repos) - 1
    subject = (
        f"🎯 GitHub Radar: {top_name} +{extra} more ({now_ist})"
        if extra > 0
        else f"🎯 GitHub Radar: {top_name} ({now_ist})"
    )

    print(f"📧 Sending email: {subject}")
    send_email(subject, plain_body, html_body)

    update_website_data(enriched_repos, analysis_map, now_ist)

    seen_repos.update(r["full_name"] for r in enriched_repos)
    save_seen_repos(seen_repos)
    print("✅ Done! Report sent, live website data updated aur seen_repos.json save ho gayi.")


if __name__ == "__main__":
    run_agent()
