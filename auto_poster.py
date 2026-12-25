import os
import re
import sys
import json
import html
import time
import smtplib
import urllib.parse
from datetime import date, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.parse import urljoin, quote
import urllib3
import requests
from bs4 import BeautifulSoup

# Some government portals have broken HTTPS certificates, so certificate checks are skipped for them.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ================= SECRETS & CONFIGURATION =================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
BLOGGER_EMAIL = os.environ.get("BLOGGER_EMAIL")
SENDER_GMAIL = os.environ.get("SENDER_GMAIL")
GMAIL_APP_PASS = os.environ.get("GMAIL_APP_PASS")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

WHATSAPP_INSTANCE_ID = os.environ.get("WHATSAPP_INSTANCE_ID")
WHATSAPP_API_TOKEN = os.environ.get("WHATSAPP_API_TOKEN")

# Failure reports go to a private admin Telegram chat (optional).
ADMIN_TELEGRAM_BOT_TOKEN = os.environ.get("ADMIN_TELEGRAM_BOT_TOKEN")
# Blogger API: posts arrive at once and hand back their address. Without these the bot
# falls back to post-by-email, which is slower and loses posts.
BLOGGER_BLOG_ID = os.environ.get("BLOGGER_BLOG_ID")
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
GOOGLE_REFRESH_TOKEN = os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN")
QUIET = os.environ.get("QUIET_POSTING") == "1"  # re-post without alerting the channel again
ADMIN_TELEGRAM_CHAT_ID = (os.environ.get("ADMIN_TELEGRAM_CHAT_ID") or "").strip()

# DRY_RUN=1 lists what would be posted without calling Gemini, email or Telegram, and changes no files.
DRY_RUN = os.environ.get("DRY_RUN") == "1"
# BASELINE=1 marks every link currently on the portals as already seen, without posting.
# Run it once when switching to this bot so only notices published after that get posted.
BASELINE = os.environ.get("BASELINE") == "1"
# With BASELINE=1, BASELINE_KEEP_DAYS=7 leaves notices dated in the last 7 days unseen, so they still get posted.
BASELINE_KEEP_DAYS = int(os.environ.get("BASELINE_KEEP_DAYS") or 0)
# A notice older than this is recorded as seen but never posted. The portals keep their whole back
# catalogue on the page — RPSC still lists press notes from 2019 — and a link we have not happened
# to record yet is not news just because it is new to us. 0 turns the check off.
# Three days: a notice a student reads on the channel should still be worth acting on, and an exam
# date or a last date announced a fortnight ago usually is not. The bot reads the portals several
# times a day, so anything genuinely new is seen well inside this window.
MAX_NOTICE_AGE_DAYS = int(os.environ.get("MAX_NOTICE_AGE_DAYS") or 3)
# Every portal is read from one computer in India now. The split existed because GitHub's
# servers are turned away by RPSC and RSMSSB, so half the portals ran there and half here; two
# runs meant two sets of history, and the hosted half published by email, which lost about a
# third of what it sent. One run, one history, one way of publishing.
LIST_ONLY = os.environ.get("LIST_NOTICES") == "1"  # print every notice found, post nothing

WEBSITE_DOMAIN = "https://www.uniexamdose.com"
# Blogger's own feed of published posts. Public, no key, and the only way an
# emailed-in post tells us its address.
FEED_URL = f"{WEBSITE_DOMAIN}/feeds/posts/default?alt=json&max-results=25"
WHATSAPP_CHANNEL_URL = "https://whatsapp.com/channel/0029Vb8wG4W4o7qDPLg0JZ2L"
HISTORY_FILE = "posted_notices_india.json"
ATTEMPTS_FILE = "notice_attempts_india.json"
# Alerts waiting for Blogger to publish their post, so they can carry its address.
PENDING_FILE = "pending_alerts_india.json"
PENDING_ALERT_HOURS = 24
# Notices being re-posted after Blogger lost them. They are old by now, and the age filter
# would throw them away again, so it skips anything listed here until it has been posted.
BACKFILL_FILE = "backfill_india.json"
# Titles already written up, so a notice re-uploaded under a new URL is not posted twice.
TITLES_FILE = "posted_titles_india.json"
MAX_POSTS_PER_RUN = int(os.environ.get("MAX_POSTS_PER_RUN") or 2)
MAX_FAILURES_PER_RUN = int(os.environ.get("MAX_FAILURES_PER_RUN") or 2)
MAX_ATTEMPTS = 3              # a notice that fails in 3 separate runs is skipped for good
ADMIN_ALERT_EVERY_SECONDS = 3 * 60 * 60

# ================= TARGET PORTALS =================
TARGET_PORTALS = [
    # 1. PDUSU (शेखावाटी यूनिवर्सिटी सीकर)
    {"uni": "PDUSU Sikar", "label": "PDUSU", "type": "Academics", "url": "https://shekhauni.ac.in/Home/Academics"},
    {"uni": "PDUSU Sikar", "label": "PDUSU", "type": "Examination", "url": "https://shekhauni.ac.in/Home/Examination"},
    {"uni": "PDUSU Sikar", "label": "PDUSU, Result", "type": "Result", "url": "https://result26.shekhauniexam.in/RESULTS.aspx"},

    # 2. Rajasthan University (राजस्थान यूनिवर्सिटी, जयपुर)
    {"uni": "Rajasthan University (RU)", "label": "RU Jaipur", "type": "Circular", "url": "https://www.uniraj.ac.in/index.php?mid=196&cirid=4"},
    {"uni": "Rajasthan University (RU)", "label": "RU Jaipur, Examination", "type": "Examination", "url": "https://www.uniraj.ac.in/index.php?mid=196&cirid=3"},

    # 3. MGSU (महाराजा गंगा सिंह यूनिवर्सिटी, बीकानेर)
    {"uni": "MGSU Bikaner", "label": "MGSU, Examination", "type": "Examination", "url": "https://www.mgsubikaner.ac.in/notification/examination"},
    {"uni": "MGSU Bikaner", "label": "MGSU", "type": "Student Update", "url": "https://www.mgsubikaner.ac.in/notification/student-update"},

    # 4. RRBMU (मत्स्य यूनिवर्सिटी, अलवर)
    {"uni": "RRBMU Alwar", "label": "RRBMU", "type": "Latest Update", "url": "https://www.rrbmuniv.ac.in/LatestUpdateMore.php?link=0"},

    # 5. RPSC (राजस्थान लोक सेवा आयोग). The home page also links fixed PDFs (RTI, FAQ), so only press notes and news count.
    {"uni": "RPSC", "label": "RPSC", "type": "News & Press Note", "url": "https://rpsc.rajasthan.gov.in/",
     "only": r"/Static/(PressNotes|News)/"},
    # The news page carries what the home page only highlights: results, answer keys and
    # recruitment advertisements as well as press notes. Old question papers are left out —
    # they are a library, not news, and would post the whole archive as if it were new.
    {"uni": "RPSC", "label": "RPSC, Result", "type": "News, Result & Answer Key", "url": "https://rpsc.rajasthan.gov.in/news",
     "only": r"/Static/(PressNotes|News|Result|AnswerKeys|RecruitmentAdvertisements)/"},

    # 6. RSSB / RSMSSB (राजस्थान कर्मचारी चयन बोर्ड). /news carries the notices, press notes and recruitment updates;
    # the advertisement list is loaded by JavaScript, so it has nothing to read.
    {"uni": "RSMSSB", "label": "RSMSSB", "type": "News & Notice", "url": "https://rssb.rajasthan.gov.in/news"},

    # 7. UPSC (संघ लोक सेवा आयोग)
    {"uni": "UPSC", "label": "UPSC", "type": "Recruitment Advertisement", "url": "https://www.upsc.gov.in/recruitment/recruitment-advertisement",
     "only": r"\.pdf"},  # the page's menu links read like notices ("Active Examinations"); the advertisements are PDFs

    # 8. SSC (कर्मचारी चयन आयोग). The notice board page is built by JavaScript, so the bot reads the API behind it.
    {"uni": "SSC", "label": "SSC", "type": "Notice Board", "url": "https://ssc.gov.in/home/notice-board", "reader": "ssc_api"},
]
ACTIVE_PORTALS = TARGET_PORTALS

# ================= WHICH LINKS COUNT AS NOTICES =================
# Old versions took every link with a long title, so menus and footers were posted as "notices".
DOCUMENT_EXTENSIONS = (".pdf", ".doc", ".docx", ".jpg", ".jpeg", ".png", ".xls", ".xlsx")
SKIP_PATH_WORDS = re.compile(r"(sitemap|gallery|tender|login|contact|about|privacy|disclaimer|feedback|rti)", re.IGNORECASE)
NOTICE_WORDS = re.compile(
    r"\b(notices?|notifications?|results?|exams?|examinations?|schedule|time ?table|date ?sheet|admit|admissions?|"
    r"circulars?|advertisements?|advt|recruitment|vacanc(y|ies)|syllabus|merit|answer ?key|cut ?off|interviews?|"
    r"declared|revised|press ?note|scholarships?|applications?|last ?date|extension|counsell?ing|practicals?|"
    r"re-?evaluation|revaluation|provisional|model ?answer|objections?|shortlist(ed)?)\b",
    re.IGNORECASE,
)
HINDI_NOTICE_WORDS = ["सूचना", "परीक्षा", "परिणाम", "विज्ञप्ति", "भर्ती", "प्रवेश", "समय सारणी", "आवेदन", "अधिसूचना", "परिपत्र"]


def looks_like_notice(title, url):
    lowered = url.lower()
    if lowered.startswith(("javascript:", "mailto:", "tel:")):
        return False
    path = lowered.split("?")[0].split("#")[0]
    if path.endswith(DOCUMENT_EXTENSIONS):
        return True
    if SKIP_PATH_WORDS.search(path):
        return False
    return bool(NOTICE_WORDS.search(title)) or any(word in title for word in HINDI_NOTICE_WORDS)


class StateFileError(Exception):
    """A saved file is missing or damaged, and guessing its contents would be worse than stopping."""


def load_json(path, default, required=False):
    """Reads a saved file. A damaged one stops the run instead of being treated as empty.

    On 30 November 2026 the history could not be read, the bot carried on as if it had never seen
    a notice, and three weeks of old notices went to the channel as new.
    """
    if not os.path.exists(path):
        if required:
            raise StateFileError(f"{path} is missing")
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except ValueError as e:
        raise StateFileError(f"{path} is damaged: {e}") from e


def save_json(path, data):
    """Writes a complete copy beside the file, then swaps it in, so a power cut cannot leave half a file."""
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):
        try:
            os.replace(temp, path)
            return
        except PermissionError:  # Windows: an antivirus scan can hold the file for a moment
            if attempt == 4:
                raise
            time.sleep(0.5)


def academic_session(today=None):
    today = today or date.today()
    start = today.year if today.month >= 7 else today.year - 1
    return f"{start}-{start + 1}"


DATE_IN_TEXT = re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b")
ROW_NOISE = re.compile(r"\s*\b(size|date uploaded|uploaded on)\s*:.*$", re.IGNORECASE | re.DOTALL)


def find_date(text):
    """The first past dd-mm-yyyy (or dd/mm/yyyy) date in the text, or None. Future dates are deadlines, not publish dates."""
    for d, m, y in DATE_IN_TEXT.findall(text or ""):
        try:
            found = date(int(y), int(m), int(d))
        except ValueError:
            continue
        if found <= date.today():
            return found
    return None


UPLOAD_STAMP = re.compile(r"_(20\d{2})(\d{2})(\d{2})\d{6,9}(?=\.\w+$)")


NAMED_MONTH = re.compile(r"(?<!\d)(\d{1,2})(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*-?(?:20)?(\d{2})(?!\d)", re.IGNORECASE)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def find_date_in_url(url):
    """The date in a file's name, for portals that print none.

    "1529-15-12-2026.pdf", "551-30nov26.pdf", "..._20251122150957457.pdf".
    """
    name = url.split("?")[0].split("#")[0].rsplit("/", 1)[-1]
    stamp = UPLOAD_STAMP.search(name)
    if stamp:
        year, month, day = stamp.groups()
        return find_date(f"{day}-{month}-{year}")
    named = NAMED_MONTH.search(name)
    if named:
        day, month, year = named.groups()
        return find_date(f"{day}-{MONTHS.index(month.lower()) + 1}-20{year}")
    return find_date(name)


def posting_order(notices):
    """Dated notices first, newest first; then the undated ones, one from each portal in turn.

    Without this the first portal in the list is always served first, and a long queue there keeps
    every other portal waiting.
    """
    dated = sorted((n for n in notices if n["date"]), key=lambda n: n["date"], reverse=True)
    turn, undated = {}, []
    for n in notices:
        if not n["date"]:
            turn[n["uni"]] = turn.get(n["uni"], 0) + 1
            undated.append((turn[n["uni"]], n))
    return dated + [n for _, n in sorted(undated, key=lambda pair: pair[0])]


LEADING_DATE = re.compile(r"^\s*\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\s*[-–—|:,]*\s*")


def strip_leading_date(title):
    """RPSC and RSMSSB print the publish date in front of the link text; the post has its own."""
    cleaned = LEADING_DATE.sub("", title).strip()
    return cleaned if len(cleaned) >= 12 else title


def title_from_row(a):
    """For links that only say "View" or "Click Here": the notice title is the longest other cell in the table row."""
    row = a.find_parent("tr")
    if not row:
        return "", ""
    cells = [c for c in row.find_all(["td", "th"]) if a not in c.find_all("a")]
    texts = [ROW_NOISE.sub("", c.get_text(" ", strip=True)).strip(" |-") for c in cells]
    texts = [t for t in texts if t and not DATE_IN_TEXT.fullmatch(t)]
    return (max(texts, key=len) if texts else ""), row.get_text(" ", strip=True)


def fetch_page(portal):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    url = portal.get("api_url", portal["url"])
    try:
        res = requests.get(url, headers=headers, timeout=20, verify=False)
        if res.status_code != 200:
            print(f"⚠️ {portal['uni']} ({url}): HTTP {res.status_code}")
            return None
        # RPSC's firewall refuses with this page and a 200, which used to read as "no notices".
        if len(res.text) < 5000 and "page can't be displayed" in res.text.replace("\u2019", "'").replace("&#39;", "'"):
            print(f"⚠️ {portal['uni']} ({url}): blocked by the site's firewall")
            return None
        return res
    except Exception as e:
        print(f"⚠️ Error reading {portal['uni']} ({url}): {e}")
        return None


def make_notice(portal, title, url, notice_date):
    return {
        "title": title,
        "url": url,
        "uni": portal["uni"],
        "label": portal["label"],
        "type": portal["type"],
        "date": notice_date.isoformat() if notice_date else None,
    }


def fetch_ssc_notices(portal):
    """SSC's notice board is filled in by JavaScript from this API, newest first."""
    portal = dict(portal, api_url=(
        "https://ssc.gov.in/api/general-website/portal/notice-boards?page=1&limit=30&contentType=notice-boards"
        "&key=createdAt&order=DESC&isAttachment=true&language=english"
        "&attributes=id,headline,examId,contentType,redirectUrl,startDate,endDate,language,createdAt"
    ))
    res = fetch_page(portal)
    if res is None:
        return None
    try:
        items = res.json().get("data") or []
    except ValueError:
        print(f"⚠️ {portal['uni']}: the notice API did not return JSON")
        return None
    notices = []
    for item in items:
        title = " ".join((item.get("headline") or "").split())
        files = item.get("attachments") or []
        if files and files[0].get("path"):
            url = "https://ssc.gov.in/api/attachment/" + quote(files[0]["path"].replace("\\", "/"))
        elif item.get("redirectUrl"):
            url = urljoin("https://ssc.gov.in/", item["redirectUrl"])
        else:
            continue
        created = item.get("createdAt") or ""
        notices.append(make_notice(portal, title, url, date.fromisoformat(created[:10]) if created else None))
    return notices


def fetch_notices_from_portal(portal):
    """Returns the portal's notice links, or None if the portal couldn't be read."""
    if portal.get("reader") == "ssc_api":
        return fetch_ssc_notices(portal)
    res = fetch_page(portal)
    if res is None:
        return None

    soup = BeautifulSoup(res.text, "html.parser")
    only = re.compile(portal["only"]) if portal.get("only") else None
    notices = []
    for a in soup.find_all("a", href=True):
        title = a.get_text(" ", strip=True)
        href = a["href"].strip()
        if not href or href.startswith("#"):
            continue
        full_url = urljoin(portal["url"], href)
        if only and not only.search(full_url):
            continue
        row = a.find_parent(["tr", "li"])  # the publish date is often next to the link (RSMSSB: "03-10-2026 - Title")
        row_text = row.get_text(" ", strip=True) if row else ""
        if len(title) < 12:
            title, row_text = title_from_row(a)
            if len(title) < 12:
                continue
            if not full_url.lower().split("?")[0].endswith(DOCUMENT_EXTENSIONS):
                # Several results share one page (e.g. NEP_RESULT.aspx), so the title tells them apart.
                full_url = f"{full_url}#{quote(title[:80])}"
        if not looks_like_notice(title, full_url):
            continue
        notice_date = find_date(title) or find_date(row_text) or find_date_in_url(full_url)
        notices.append(make_notice(portal, strip_leading_date(title), full_url, notice_date))
    return notices


def generate_ai_post(notice):
    """100% SEO-Optimized Post via Gemini"""
    from google import genai  # imported here so DRY_RUN works without the package

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
    आप UniExam Dose (राजस्थान का अग्रणी शिक्षा व भर्ती पोर्टल - www.uniexamdose.com) के शीर्ष SEO विशेषज्ञ और संपादक हैं।
    संस्था/आयोग: {notice['uni']}
    श्रेणी: {notice['type']}
    नोटिस शीर्षक: {notice['title']}
    डाउनलोड लिंक: {notice['url']}

    Google Search में #1 रैंक करने के लिए 100% SEO-Optimized हिंदी HTML ब्लॉग पोस्ट लिखें:

    [MANDATORY SEO STRUCTURE]:
    1. INTRODUCTION (SEO Meta Snippet): 120-150 शब्दों में आकर्षक विवरण जिसमें मुख्य कीवर्ड्स (Exam, Result, Notice, Time Table, Date) स्वाभाविक रूप से आएं।
    2. OVERVIEW TABLE: एक सुंदर, स्वच्छ HTML टेबल (Table with border-collapse) जिसमें:
       - Board / University: {notice['uni']}
       - Notice Type: {notice['type']}
       - Session: {academic_session()}
       - Category: Latest Official Update
       - Official Website: UniExam Dose Guide
    3. KEY HIGHLIGHTS (H2): मुख्य नियम, तिथियां और महत्वपूर्ण बिंदु (Bullet points में)।
    4. STEP-BY-STEP CHECK PROCESS (H2): छात्र या अभ्यर्थी इस नोटिस/रिजल्ट को कैसे चेक करें (Numbered List 1, 2, 3)।
    5. BIG CALL-TO-ACTION DOWNLOAD BUTTON:
       <div style="text-align:center;margin:30px 0;">
         <a href="{notice['url']}" target="_blank" rel="noopener nofollow" style="background:#1d4ed8;color:#ffffff;padding:16px 34px;border-radius:30px;text-decoration:none;font-weight:800;font-size:1.15rem;display:inline-block;box-shadow:0 5px 20px rgba(29,78,216,0.35);transition:0.3s;">📥 आधिकारिक नोटिस / रिजल्ट पीडीएफ डाउनलोड करें &#8594;</a>
       </div>
    6. FREQUENTLY ASKED QUESTIONS (H2): छात्रों द्वारा पूछे जाने वाले 3 सामान्य सवाल और उनके सटीक उत्तर।
       हर सवाल-जवाब बिल्कुल इसी ढाँचे में लिखें (यही ढाँचा Google के FAQ रिच रिज़ल्ट के लिए पढ़ा जाता है):
       <div class="faq-item"><h3 class="faq-q">सवाल यहाँ</h3><p class="faq-a">जवाब यहाँ</p></div>
    7. SOCIAL INVITE:
       <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:12px;padding:16px;text-align:center;margin-top:25px;">
         <p style="margin:0 0 8px;font-weight:700;color:#166534;">🔔 सबसे तेज़ अपडेट पाने के लिए हमारे चैनल जॉइन करें:</p>
         <a href="{WHATSAPP_CHANNEL_URL}" target="_blank" style="background:#16a34a;color:#fff;padding:8px 18px;border-radius:20px;text-decoration:none;font-weight:700;display:inline-block;margin:4px;">📲 Join WhatsApp Channel</a>
       </div>

    शुद्ध HTML कोड दें। Markdown backticks (```) बिल्कुल न लगाएं।
    """
    response = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    text = (response.text or "").strip()
    if not text:
        raise RuntimeError("Gemini returned an empty post")
    return re.sub(r"^```(?:html)?\s*|\s*```$", "", text)


FAQ_PATTERN = re.compile(
    r'<h3[^>]*class="faq-q"[^>]*>(.*?)</h3>\s*<p[^>]*class="faq-a"[^>]*>(.*?)</p>',
    re.S,
)


def faq_schema(html_content):
    """FAQPage markup for the questions already written into the post.

    Google can show these questions directly under the search result. It is built here from
    the post's own text rather than asked of the model, so it can never disagree with what the
    page says, and a post whose FAQ came out in another shape simply gets no markup.
    """
    items = []
    for question, answer in FAQ_PATTERN.findall(html_content):
        q = re.sub(r"<[^>]+>", "", question).strip()
        a = re.sub(r"<[^>]+>", "", answer).strip()
        if q and a:
            items.append({
                "@type": "Question",
                "name": q,
                "acceptedAnswer": {"@type": "Answer", "text": a},
            })
    if not items:
        return ""
    data = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": items}
    return '\n<script type="application/ld+json">' + json.dumps(data, ensure_ascii=False) + "</script>"


def blogger_access_token():
    """A fresh access token from the refresh token, or None if the API is not configured."""
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN and BLOGGER_BLOG_ID):
        return None
    res = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "refresh_token": GOOGLE_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    token = res.json().get("access_token")
    if not token:
        raise RuntimeError(f"Google sign-in failed: {res.json().get('error_description') or res.json().get('error')}")
    return token


def publish_via_api(notice, html_content):
    """Publishes the post through the Blogger API and returns its address.

    Post-by-email loses posts. Of 98 the bot emailed in October, 36 never appeared on the blog —
    no draft, no error, nothing — while the bot logged each one as sent and alerted students
    about a page that did not exist. The API either returns the post or raises, and it hands back
    the address straight away, so the alert can carry it instead of guessing at a search.
    """
    token = blogger_access_token()
    if not token:
        return None
    res = requests.post(
        f"https://www.googleapis.com/blogger/v3/blogs/{BLOGGER_BLOG_ID}/posts/",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"kind": "blogger#post", "title": post_title(notice), "content": html_content},
        timeout=60,
    )
    body = res.json()
    if res.status_code >= 300 or not body.get("url"):
        raise RuntimeError(f"Blogger API {res.status_code}: {str(body.get('error', {}).get('message', body))[:200]}")
    print(f"✅ Blogger पर पोस्ट हुआ (API): {body['url']}")
    return body["url"]

def publish_to_blogger(notice, html_content):
    """Blogger पर पोस्ट पब्लिश करना (SEO Labels के साथ). Raises if it fails."""
    if not (BLOGGER_EMAIL and SENDER_GMAIL and GMAIL_APP_PASS):
        raise RuntimeError("Blogger email secrets (BLOGGER_EMAIL, SENDER_GMAIL, GMAIL_APP_PASS) are missing")

    title = post_title(notice)
    msg = MIMEMultipart("alternative")
    msg["Subject"] = title
    msg["From"] = SENDER_GMAIL
    msg["To"] = BLOGGER_EMAIL

    # A line reading "Labels: …" used to be appended here. Blogger's post-by-email cannot set
    # labels, so it was only grey text pretending to be them — no label pages, no links, nothing
    # to click. What does help is telling Google what the FAQ at the foot of the post says.
    full_html = html_content + faq_schema(html_content)
    msg.attach(MIMEText(full_html, "html"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
        server.login(SENDER_GMAIL, GMAIL_APP_PASS)
        server.sendmail(SENDER_GMAIL, BLOGGER_EMAIL, msg.as_string())
    print(f"✅ Blogger पर सफलतापूर्वक पोस्ट हुआ: {title}")


def load_posted_titles():
    """The titles we have already written up, so a re-uploaded notice is not posted twice.

    The history is keyed on the notice's URL, and RPSC re-uploads a PDF under a fresh GUID when
    it corrects anything — the same notice then looks new. The first run seeds this from the blog
    itself, so notices posted before this existed are covered too.
    """
    titles = load_json(TITLES_FILE, None)
    if titles is not None:
        return set(titles)
    seeded = set()
    try:
        # Deeper than the lookup feed: this is every notice already on the blog.
        seed_url = FEED_URL.replace("max-results=25", "max-results=250")
        feed = requests.get(f"{seed_url}&_={int(time.time())}", timeout=60).json()
        for entry in feed.get("feed", {}).get("entry", []):
            seeded.add(_match_key(strip_post_title(entry.get("title", {}).get("$t", ""))))
    except Exception as e:
        print(f"⚠️ पुराने पोस्ट्स की सूची नहीं मिली: {e}")
    seeded.discard("")
    if not (DRY_RUN or BASELINE):
        save_json(TITLES_FILE, sorted(seeded))
    print(f"📚 ब्लॉग से {len(seeded)} पुराने शीर्षक पढ़े गए (दोबारा पोस्ट रोकने के लिए)।")
    return seeded


def strip_post_title(title):
    """The notice title inside a post title: "[RPSC] X - Latest Update & Download" -> "X"."""
    without_uni = re.sub(r"^\s*\[[^\]]+\]\s*", "", title or "")
    return re.sub(r"\s*-\s*Latest Update & Download\s*$", "", without_uni).strip()

def post_title(notice):
    """Blogger पर पोस्ट का टाइटल — ईमेल और फीड लुकअप, दोनों यहीं से लेते हैं।"""
    return f"[{notice['uni']}] {notice['title']} - Latest Update & Download"


def _match_key(text):
    return re.sub(r"\s+", " ", text or "").strip().lower()


def find_published_post_url(title, tries=3, gap=20):
    """The address of the post we just emailed in, once Blogger has published it.

    Blogger can take hours to publish a post that arrived by email, so this usually comes back
    empty and the alert waits in the pending queue for a later run.

    Post-by-email tells us nothing about where the post landed, so the alert used to link to a
    search for the first 35 characters of the title. That cut words in half — "...Date change of
    Int" — and Blogger matches whole words, so students tapped the alert and read "Nothing found".
    The public feed needs no key and carries the real address, which Blogger builds with a random
    suffix (…ru-notice_01251156367.html) that we could never have guessed.
    """
    wanted = _match_key(title)
    for attempt in range(tries):
        if attempt:
            time.sleep(gap)
        try:
            # A fresh query string each time, so no cache can hand us yesterday's feed.
            feed = requests.get(f"{FEED_URL}&_={int(time.time())}", timeout=30).json()
        except Exception as e:
            print(f"⚠️ Blogger फीड नहीं पढ़ी जा सकी: {e}")
            continue
        for entry in feed.get("feed", {}).get("entry", []):
            if _match_key(entry.get("title", {}).get("$t")) != wanted:
                continue
            for link in entry.get("link", []):
                if link.get("rel") == "alternate" and link.get("href"):
                    print(f"🔗 पोस्ट का पता मिला: {link['href']}")
                    return link["href"]
    print("⚠️ पोस्ट अभी फीड में नहीं आई।")
    return None


def get_website_search_link(notice):
    """Fallback for an alert sent before Blogger has published the post.

    Whole words only: Blogger has no prefix matching, so half a word matches nothing at all.
    """
    words = re.findall(r"[\wऀ-ॿ]+", notice.get("title", ""), re.UNICODE)
    query = " ".join(words[:6]).strip() or notice.get("uni", "Notice")
    encoded = urllib.parse.quote_plus(query)
    return f"{WEBSITE_DOMAIN}/search?q={encoded}"


def queue_pending_alert(notice):
    """Keeps an alert back until we know the post's address.

    Blogger can take several minutes to publish a post that arrived by email, and until it does
    there is no address to send. A search for the title is not good enough as a substitute: RPSC
    alone issues a dozen notices called "Press Note Regarding Online Detailed Application Form
    for ...", so the student opens a list and the notice they were sent is second or tenth. So
    the alert waits here and the next run sends it, late but pointing at the right notice.
    """
    pending = load_json(PENDING_FILE, [])
    pending.append({"notice": notice, "title": post_title(notice), "queued_at": time.time()})
    save_json(PENDING_FILE, pending)
    print("📭 अलर्ट रोका गया — अगली बार पोस्ट का पता मिलते ही भेजा जाएगा।")


def send_pending_alerts():
    """Sends the alerts held back by earlier runs, now that Blogger has published their posts."""
    pending = load_json(PENDING_FILE, [])
    if not pending:
        return
    still_waiting, sent = [], 0
    for item in pending:
        age_hours = (time.time() - item.get("queued_at", 0)) / 3600
        url = find_published_post_url(item["title"], tries=2, gap=5)
        if url:
            send_telegram_alert(item["notice"], url)
            send_whatsapp_alert(item["notice"], url)
            sent += 1
        elif age_hours < PENDING_ALERT_HOURS:
            still_waiting.append(item)
        else:
            # A day without the post appearing is not a timing problem any more.
            notify_admin(f"⚠️ अलर्ट नहीं भेजा जा सका — पोस्ट फीड में नहीं मिली:\n{html.escape(item['title'][:200])}")
    save_json(PENDING_FILE, still_waiting)
    if sent:
        print(f"📬 रुके हुए {sent} अलर्ट भेजे गए।")

def send_telegram_alert(notice, link=None):
    """Telegram अलर्ट - छात्र सीधे UniExam Dose वेबसाइट पर आएगा"""
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("⚠️ Telegram Secrets missing.")
        return

    safe_uni = html.escape(notice.get('uni', 'UniExam Dose'))
    safe_title = html.escape(notice.get('title', 'Update'))
    website_url = link or get_website_search_link(notice)  # the fallback is a safety net; main() queues instead

    message = (
        f"🚨 <b>{safe_uni} ताज़ा अपडेट जारी!</b>\n\n"
        f"📌 <b>{safe_title}</b>\n\n"
        f"📝 पूरी जानकारी, मुख्य नियम व आधिकारिक डाउनलोड लिंक UniExam Dose वेबसाइट पर उपलब्ध है:\n\n"
        f"🔗 <b>यहाँ क्लिक करके पढ़ें व डाउनलोड करें:</b>\n"
        f"👉 {website_url}\n\n"
        f"🌐 <i>पोर्टल: UniExam Dose (सबसे तेज़ शिक्षा समाचार)</i>"
    )
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}
    try:
        res = requests.post(url, json=payload, timeout=30)
        if res.json().get("ok"):
            print("✅ Telegram पर अलर्ट भेजा गया (UniExam Dose Website Link)!")
        else:
            print(f"❌ Telegram Error: {res.json().get('description')}")
    except Exception as e:
        print(f"Telegram error: {e}")


def send_whatsapp_alert(notice, link=None):
    """WhatsApp Channel अलर्ट - छात्र सीधे UniExam Dose वेबसाइट पर आएगा"""
    if not (WHATSAPP_INSTANCE_ID and WHATSAPP_API_TOKEN):
        return

    website_url = link or get_website_search_link(notice)  # the fallback is a safety net; main() queues instead

    message = (
        f"🚨 *{notice['uni']} ताज़ा अपडेट जारी!*\n\n"
        f"📌 *{notice['title']}*\n\n"
        f"📝 पूरी जानकारी, मुख्य बिंदु व PDF डाउनलोड लिंक वेबसाइट पर देखें:\n"
        f"👉 {website_url}\n\n"
        f"📲 *Join WhatsApp Channel:* {WHATSAPP_CHANNEL_URL}\n"
        f"🌐 _UniExam Dose Portal_"
    )

    url = f"https://api.green-api.com/waInstance{WHATSAPP_INSTANCE_ID}/sendMessage/{WHATSAPP_API_TOKEN}"
    payload = {
        "chatId": "0029Vb8wG4W4o7qDPLg0JZ2L@newsletter",
        "message": message
    }
    try:
        res = requests.post(url, json=payload, timeout=15)
        if res.status_code == 200:
            print("✅ WhatsApp Channel पर अलर्ट भेजा गया (UniExam Dose Website Link)!")
        else:
            print(f"❌ WhatsApp API Status: {res.status_code} - {res.text}")
    except Exception as e:
        print(f"WhatsApp error: {e}")


def notify_admin(text):
    """Sends a problem report to the admin Telegram bot. Never raises."""
    if not (ADMIN_TELEGRAM_BOT_TOKEN and ADMIN_TELEGRAM_CHAT_ID):
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{ADMIN_TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": ADMIN_TELEGRAM_CHAT_ID, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=30,
        )
    except Exception as e:
        print(f"Admin alert error: {e}")


def main():
    history = load_json(HISTORY_FILE, [], required=not BASELINE)
    attempts = load_json(ATTEMPTS_FILE, {})
    seen = set(history)

    if not (DRY_RUN or BASELINE):
        send_pending_alerts()

    print("🔍 सभी यूनिवर्सिटी व भर्ती आयोगों को स्कैन किया जा रहा है...")
    notices, urls, failed_portals = [], set(), 0
    for portal in ACTIVE_PORTALS:
        found = fetch_notices_from_portal(portal)
        if found is None:
            failed_portals += 1
            continue
        for notice in found:
            if notice["url"] not in urls:  # the same link can appear on several pages
                urls.add(notice["url"])
                notices.append(notice)

    if LIST_ONLY:
        for n in notices:
            print(f"NOTICE	{n['uni']}	{n['date'] or ''}	{n['title']}	{n['url']}")
        return

    new_notices = [n for n in notices if n["url"] not in seen]

    # The same notice under a new URL is not new. RPSC re-uploads a corrected PDF with a fresh
    # GUID, which is how the same press note went up twice last week.
    posted_titles = load_posted_titles()
    repeats = [n for n in new_notices if _match_key(n["title"]) in posted_titles]
    if repeats:
        new_notices = [n for n in new_notices if n not in repeats]
        if not (DRY_RUN or BASELINE):
            history.extend(n["url"] for n in repeats)
            seen.update(n["url"] for n in repeats)
            save_json(HISTORY_FILE, history)

    # Old notices are not news. A portal lists everything it has ever published, so a link can be
    # new to us and years old on the page; those are recorded as seen so they never come round
    # again, and only genuinely recent ones go on to be written up. A notice with no readable date
    # still posts — we cannot tell, and there are only ever a few.
    cutoff = (date.today() - timedelta(days=MAX_NOTICE_AGE_DAYS)).isoformat() if MAX_NOTICE_AGE_DAYS else None
    backfill = set(load_json(BACKFILL_FILE, []))
    stale = [n for n in new_notices if cutoff and n["date"] and n["date"] < cutoff and n["url"] not in backfill]
    if stale:
        new_notices = [n for n in new_notices if n not in stale]
        if not (DRY_RUN or BASELINE):
            history.extend(n["url"] for n in stale)
            seen.update(n["url"] for n in stale)
            save_json(HISTORY_FILE, history)

    new_notices = posting_order(new_notices)

    print(f"कुल नोटिस लिंक्स: {len(notices)} | नए नोटिस: {len(new_notices)} | "
          f"पुराने (छोड़े गए): {len(stale)} | पहले से पोस्ट (छोड़े गए): {len(repeats)} | "
          f"पढ़ नहीं पाए पोर्टल: {failed_portals}")

    if DRY_RUN:
        for n in new_notices[:50]:
            print(f"  [{n['uni']} / {n['type']} / {n['date'] or 'no date'}] {n['title'][:90]}\n      {n['url']}")
        for n in stale[:10]:
            print(f"  (skipped, {n['date']}) [{n['uni']}] {n['title'][:80]}")
        print("DRY_RUN: nothing was posted and no files were changed.")
        return

    if BASELINE:
        if failed_portals:
            # A portal that was down would post its whole back catalogue on the next normal run.
            print("BASELINE: stopped, because some portals could not be read. Run it again.")
            return
        keep_from = (date.today() - timedelta(days=BASELINE_KEEP_DAYS)).isoformat() if BASELINE_KEEP_DAYS else None
        marked = [n for n in new_notices if not (keep_from and n["date"] and n["date"] >= keep_from)]
        history.extend(n["url"] for n in marked)
        save_json(HISTORY_FILE, history)
        save_json(ATTEMPTS_FILE, attempts)
        print(f"BASELINE: marked {len(marked)} current links as seen, left {len(new_notices) - len(marked)} recent ones to post. Nothing was posted.")
        return

    posted, failed, errors = 0, [], []
    for notice in new_notices:
        if posted >= MAX_POSTS_PER_RUN or len(failed) >= MAX_FAILURES_PER_RUN:
            break
        print(f"\n🚀 SEO पोस्ट तैयार हो रही है: [{notice['uni']}] {notice['title']}")
        try:
            post_html = generate_ai_post(notice)
            post_url = publish_via_api(notice, post_html)
            if not post_url:
                publish_to_blogger(notice, post_html)
        except Exception as e:
            print(f"❌ पोस्ट नहीं हुआ: {e}")
            failed.append(notice)
            errors.append(f"• {html.escape(notice['uni'])}: {html.escape(notice['title'][:70])}\n  {html.escape(str(e)[:200])}")
            continue

        posted += 1
        if notice["url"] in backfill:
            backfill.discard(notice["url"])
            save_json(BACKFILL_FILE, sorted(backfill))
        posted_titles.add(_match_key(notice["title"]))
        save_json(TITLES_FILE, sorted(posted_titles))
        history.append(notice["url"])
        seen.add(notice["url"])
        attempts.pop(notice["url"], None)
        save_json(HISTORY_FILE, history)  # saved after every post, so a later crash can't cause duplicates
        # Blogger publishes an emailed post a minute or so later; wait for it so the alert can
        # point at the post itself instead of a search for its title.
        # Only the email path has to go looking; the API already told us.
        if not post_url:
            post_url = find_published_post_url(post_title(notice))
        if QUIET:
            print("🔇 अलर्ट नहीं भेजा गया (QUIET_POSTING).")
        elif post_url:
            send_telegram_alert(notice, post_url)
            send_whatsapp_alert(notice, post_url)
        else:
            queue_pending_alert(notice)

    # Only count failures against a notice when something else worked this run; if everything
    # failed (bad key, Gmail down), the problem isn't the notice, so it stays in the queue.
    if posted and failed:
        for notice in failed:
            count = attempts.get(notice["url"], 0) + 1
            if count >= MAX_ATTEMPTS:
                history.append(notice["url"])
                attempts.pop(notice["url"], None)
                errors.append(f"  ↳ skipped for good after {MAX_ATTEMPTS} failed runs: {html.escape(notice['title'][:70])}")
            else:
                attempts[notice["url"]] = count
    if failed_portals == len(ACTIVE_PORTALS):
        errors.append("• Could not read any portal (network problem or every site is down).")

    if errors and time.time() - attempts.get("__last_admin_alert__", 0) > ADMIN_ALERT_EVERY_SECONDS:
        notify_admin(f"⚠️ <b>Notice bot problems</b>\nPosted {posted}, waiting {len(new_notices) - posted}\n\n" + "\n".join(errors))
        attempts["__last_admin_alert__"] = time.time()

    save_json(HISTORY_FILE, history)
    save_json(ATTEMPTS_FILE, attempts)
    print(f"✨ टास्क पूरा हुआ! पोस्ट हुए: {posted} | बाकी नए नोटिस: {len(new_notices) - posted}")


if __name__ == "__main__":
    try:
        main()
    except StateFileError as e:
        print(f"❌ Stopped, nothing was posted: {e}")
        if not DRY_RUN:
            notify_admin(f"🛑 <b>Notice bot stopped</b>\n{html.escape(str(e))}\nNothing is posted until the file is restored from git.")
        sys.exit(1)
