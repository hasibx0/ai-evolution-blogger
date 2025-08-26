# File: ai_email_poster_secure.py
# Save this content as ai_email_poster_secure.py

import os
import re
import json
import time
import random
import smtplib
import hashlib
import logging
import tempfile
import requests
import feedparser
import html
import subprocess
from email.message import EmailMessage
from datetime import datetime, timezone
from urllib.parse import quote_plus

# ---------------- Configurable runtime params ----------------
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))         # seconds for HTTP requests
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))             # network retries
RETRY_BACKOFF = float(os.getenv("RETRY_BACKOFF", "1.5"))     # multiplier
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-3.5-turbo")
LOG_FILE = "posted_log.json"
# -------------------------------------------------------------

# ---------------- Logging (no secrets) ----------------
logger = logging.getLogger("ai_email_poster")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s: %(message)s"))
logger.addHandler(handler)

# ----------------- Environment variables -----------------
GMAIL_USER = os.getenv("GMAIL_USER")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")
BLOGGER_POST_EMAIL = os.getenv("BLOGGER_POST_EMAIL")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")           # provided in Actions automatically
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY") # provided in Actions env step
GIT_BRANCH = os.getenv("GITHUB_REF", "refs/heads/main").split("/")[-1]

# basic validation
def is_valid_email(e):
    if not e:
        return False
    return re.match(r"^[^@]+@[^@]+\.[^@]+$", e) is not None

if not GMAIL_USER or not GMAIL_APP_PASSWORD or not BLOGGER_POST_EMAIL:
    logger.error("Missing required environment variables. Set GMAIL_USER, GMAIL_APP_PASSWORD, BLOGGER_POST_EMAIL in GitHub Secrets.")
    raise SystemExit(1)

if not is_valid_email(GMAIL_USER):
    logger.error("GMAIL_USER does not look like a valid email.")
    raise SystemExit(1)

if not is_valid_email(BLOGGER_POST_EMAIL):
    logger.error("BLOGGER_POST_EMAIL does not look like a valid email. Check your Blogger 'post by email' setting.")
    raise SystemExit(1)

# ---------------- utilities ----------------
def requests_retry_session(retries=MAX_RETRIES, backoff_factor=RETRY_BACKOFF, session=None):
    session = session or requests.Session()
    adapter = requests.adapters.HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session

def safe_json_loads(s):
    try:
        return json.loads(s)
    except Exception:
        return None

def atomic_write_json(path, data):
    tmp_fd, tmp_path = tempfile.mkstemp(prefix="tmp_", suffix=".json")
    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)

def compute_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

# ---------------- posted log ----------------
def load_log():
    if not os.path.exists(LOG_FILE):
        return {"posts": []}
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning("Failed to read log, starting fresh. Error: %s", e)
        return {"posts": []}

def save_log(log):
    try:
        atomic_write_json(LOG_FILE, log)
    except Exception as e:
        logger.error("Failed to save posted log: %s", e)

# ---------------- research helpers ----------------
def fetch_wikipedia_summary(term):
    try:
        slug = term.replace(" ", "_")
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote_plus(slug)}"
        s = requests_retry_session().get(url, timeout=HTTP_TIMEOUT)
        if s.status_code == 200:
            j = s.json()
            return j.get("extract", "")
    except Exception as e:
        logger.debug("Wikipedia fetch error: %s", e)
    return ""

def fetch_google_news_snippets(query, max_items=3):
    snippets = []
    try:
        rss = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        feed = feedparser.parse(rss)
        for entry in feed.entries[:max_items]:
            title = entry.get("title", "")
            summary = entry.get("summary", "")
            snippets.append(f"{title}. {summary}")
    except Exception as e:
        logger.debug("Google News fetch error: %s", e)
    return snippets

def fetch_arxiv_titles(query, max_items=3):
    out = []
    try:
        q = quote_plus(query)
        url = f"http://export.arxiv.org/api/query?search_query=all:{q}&start=0&max_results={max_items}"
        r = requests_retry_session().get(url, timeout=HTTP_TIMEOUT)
        feed = feedparser.parse(r.text)
        for entry in feed.entries[:max_items]:
            out.append(entry.get("title",""))
    except Exception as e:
        logger.debug("arXiv fetch error: %s", e)
    return out

def gather_research(topic):
    ctx = []
    w = fetch_wikipedia_summary(topic)
    if w:
        ctx.append("Wikipedia: " + w)
    news = fetch_google_news_snippets(topic)
    ctx.extend(news)
    arx = fetch_arxiv_titles(topic)
    ctx.extend(arx)
    random.shuffle(ctx)
    return ctx[:6]

# ---------------- email sender (secure) ----------------
def send_email(subject, html_body):
    safe_subject = html.escape(subject)[:180]
    msg = EmailMessage()
    msg["Subject"] = safe_subject
    msg["From"] = GMAIL_USER
    msg["To"] = BLOGGER_POST_EMAIL
    msg.set_content("This email contains an HTML post for Blogger.")
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            smtp.send_message(msg)
    except Exception as e:
        logger.error("Failed to send email: %s", e)
        raise

# ---------------- main job ----------------
TOPICS = ["AI Evolution"]  # Add more topics as needed

def job():
    log = load_log()
    used_topics = {p.get("topic") for p in log.get("posts", []) if p.get("topic")}
    candidates = [t for t in TOPICS if t not in used_topics]
    topic = random.choice(candidates) if candidates else random.choice(TOPICS)
    logger.info("Selected topic: %s", topic)

    snippets = gather_research(topic)
    content_html = f"<p><strong>{topic}</strong></p>"
    if snippets:
        content_html += "<ul>"
        for s in snippets[:4]:
            content_html += f"<li>{html.escape(s)[:300]}</li>"
        content_html += "</ul>"

    # send email
    send_email(f"{topic} - Auto Post", content_html)

    log_entry = {
        "date_utc": datetime.now(timezone.utc).isoformat(),
        "title": topic,
        "topic": topic
    }
    log.setdefault("posts", []).append(log_entry)
    save_log(log)

if __name__ == "__main__":
    try:
        job()
    except SystemExit:
        raise
    except Exception as e:
        logger.exception("Unhandled exception in main: %s", e)
        raise SystemExit(1)
