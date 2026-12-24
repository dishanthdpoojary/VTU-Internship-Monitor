import os
import sys
import html
import json
import time
import argparse
import logging
import threading
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template_string

# Load environment variables from .env file if available
load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))

# Configuration
PORTAL_URL = "https://vtu.internyet.in/internships?sort_by=latest&category_ids%5B%5D=1&category_ids%5B%5D=2&category_ids%5B%5D=9&internship_type=Free&internship_mode=Remote"
API_URL = "https://vtuapi.internyet.in/api/v2/internships"
STATE_FILE = Path(__file__).with_name("seen_internships.json")

SENDER_EMAIL = os.getenv("SENDER_EMAIL", "your_email@gmail.com").strip()
SENDER_PASSWORD = os.getenv("SENDER_PASSWORD", "your_app_password").replace(" ", "").strip()
RECIPIENT_EMAIL = os.getenv("RECIPIENT_EMAIL", "prateekpkini2005@gmail.com").strip()
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))
PORT = int(os.getenv("PORT", "10000"))

PLACEHOLDER_EMAILS = {"", "your_email@gmail.com", "your_actual_gmail@gmail.com"}
PLACEHOLDER_PASSWORDS = {"", "your_app_password", "your_16_character_app_password"}

# Setup Logging (IST timestamps)
class ISTFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, tz=IST)
        return dt.strftime(datefmt or "%Y-%m-%d %I:%M:%S %p IST")

handler = logging.StreamHandler()
handler.setFormatter(ISTFormatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %I:%M:%S %p IST"))
logging.basicConfig(level=logging.INFO, handlers=[handler])
logger = logging.getLogger("VTU_Monitor")

# Global Monitor State (for web dashboard & health check)
monitor_status = {
    "is_running": True,
    "last_check_time": None,
    "total_tracked": 0,
    "total_available": 0,
    "latest_internship": None,
    "recent_internships": [],
    "total_alerts_sent": 0,
    "errors_count": 0,
    "last_error": None,
    "recipient_email": RECIPIENT_EMAIL,
}
status_lock = threading.Lock()

# Flask App for Render Port Binding
app = Flask(__name__)

HTML_DASHBOARD = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="refresh" content="60">
    <title>VTU Internship Monitor</title>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background: #0f172a; color: #f8fafc; padding: 20px; margin: 0; display: flex; justify-content: center; align-items: center; min-height: 100vh; }
        .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 28px; max-width: 640px; width: 100%; box-shadow: 0 10px 25px -5px rgba(0,0,0,0.3); }
        .badge { background: #10b981; color: #ffffff; padding: 4px 10px; border-radius: 9999px; font-size: 13px; font-weight: 600; display: inline-block; }
        .badge-error { background: #ef4444; }
        h1 { margin-top: 12px; margin-bottom: 6px; font-size: 22px; color: #ffffff; }
        p.sub { color: #94a3b8; font-size: 14px; margin-top: 0; margin-bottom: 20px; }
        .stat-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 20px; }
        .stat-box { background: #0f172a; padding: 14px; border-radius: 8px; border: 1px solid #334155; }
        .stat-label { font-size: 11px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px; }
        .stat-value { font-size: 18px; font-weight: bold; color: #38bdf8; }
        .detail-box { background: #0f172a; padding: 14px; border-radius: 8px; border: 1px solid #334155; font-size: 14px; margin-bottom: 16px; }
        .error-box { background: #450a0a; border: 1px solid #991b1b; color: #fecaca; padding: 10px 14px; border-radius: 8px; font-size: 13px; margin-bottom: 16px; }
        .list-title { font-size: 13px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; margin: 0 0 8px 0; }
        .item { padding: 10px 0; border-top: 1px solid #334155; }
        .item:first-child { border-top: none; padding-top: 2px; }
        .item a { color: #60a5fa; text-decoration: none; font-weight: 600; }
        .item a:hover { text-decoration: underline; }
        .item-meta { color: #94a3b8; font-size: 12px; margin-top: 2px; }
        .btn { display: inline-block; background: #2563eb; color: #ffffff; text-decoration: none; padding: 8px 16px; border-radius: 6px; font-weight: 600; font-size: 13px; margin-top: 4px; }
        .btn:hover { background: #1d4ed8; }
    </style>
</head>
<body>
    <div class="card">
        {% if status.last_error %}
        <span class="badge badge-error">● Fetch Error — Retrying</span>
        {% else %}
        <span class="badge">● Active &amp; Polling</span>
        {% endif %}
        <h1>VTU Internship Monitor</h1>
        <p class="sub">Automated real-time scanner for Free &amp; Remote VTU internships (API v2)</p>

        <div class="stat-grid">
            <div class="stat-box">
                <div class="stat-label">Tracked IDs</div>
                <div class="stat-value">{{ status.total_tracked }}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Available on VTU</div>
                <div class="stat-value">{{ status.total_available }}</div>
            </div>
            <div class="stat-box">
                <div class="stat-label">Alerts Fired</div>
                <div class="stat-value">{{ status.total_alerts_sent }}</div>
            </div>
        </div>

        {% if status.last_error %}
        <div class="error-box">
            <strong>Last Error:</strong> {{ status.last_error }}
        </div>
        {% endif %}

        <div class="detail-box">
            <strong>📧 Recipient:</strong> {{ status.recipient_email }}<br>
            <strong>⏱️ Last Checked:</strong> {{ status.last_check_time or "Initializing..." }}<br>
            <strong>⚠️ Errors:</strong> {{ status.errors_count }}
        </div>

        {% if status.recent_internships %}
        <div class="detail-box">
            <p class="list-title">Latest Free &amp; Remote Internships</p>
            {% for item in status.recent_internships %}
            <div class="item">
                <a href="{{ item.url }}" target="_blank" rel="noopener">{{ item.title }}</a>
                <div class="item-meta">{{ item.company }} · {{ item.duration }} · Deadline: {{ item.deadline }}</div>
            </div>
            {% endfor %}
        </div>
        {% endif %}

        <a class="btn" href="{{ portal_url }}" target="_blank" rel="noopener">Open VTU Portal Filter &rarr;</a>
    </div>
</body>
</html>
"""


@app.route("/")
def home():
    """Render status page to satisfy Render HTTP health checks."""
    with status_lock:
        current_status = dict(monitor_status)
    return render_template_string(HTML_DASHBOARD, status=current_status, portal_url=PORTAL_URL)


@app.route("/health")
def health():
    """JSON health endpoint for uptime monitors."""
    with status_lock:
        return jsonify({
            "status": "healthy",
            "monitor": monitor_status
        }), 200


def load_known_ids():
    """Load previously seen internship IDs from disk if available."""
    try:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data), True
    except Exception as e:
        logger.warning(f"Could not read state file {STATE_FILE.name}: {e}")
    return set(), False


def save_known_ids(known_ids):
    """Persist seen internship IDs to disk so restarts remember them."""
    try:
        STATE_FILE.write_text(
            json.dumps(sorted(known_ids)),
            encoding="utf-8"
        )
    except Exception as e:
        logger.warning(f"Could not save state file {STATE_FILE.name}: {e}")


def format_internship_fields(item):
    """Normalize internship fields across VTU API v2/v1 response shapes."""
    title = item.get("title") or "Untitled Internship"
    company_obj = item.get("company")
    if isinstance(company_obj, dict):
        company = company_obj.get("name") or "N/A"
    else:
        company = item.get("company_name") or "N/A"
    slug = item.get("slug") or ""
    item_url = f"https://vtu.internyet.in/internships/{slug}" if slug else PORTAL_URL

    raw_duration = item.get("duration")
    if raw_duration is None or str(raw_duration).strip() == "":
        duration = "N/A"
    else:
        duration_str = str(raw_duration).strip()
        duration = f"{duration_str} month(s)" if duration_str.isdigit() else duration_str

    work_mode = item.get("work_mode") or item.get("workMode") or "Remote"
    internship_type = item.get("type") or "Free"
    deadline = item.get("deadline") or "N/A"
    raw_positions = item.get("total_positions")
    if raw_positions is None:
        raw_positions = item.get("number_of_positions")
    positions = str(raw_positions) if raw_positions not in (None, "") else "N/A"
    desc = (item.get("description") or "").strip()

    return {
        "title": title,
        "company": company,
        "url": item_url,
        "duration": duration,
        "work_mode": work_mode,
        "type": internship_type,
        "deadline": deadline,
        "positions": positions,
        "description": desc,
    }


def fetch_latest_internships():
    """
    Fetch internship listings directly from the VTU Internyet API v2.
    Returns (items_list, total_available_count).
    """
    params = {
        "sort_by": "latest",
        "category_ids[]": ["1", "2", "9"],
        "internship_type": "Free",
        "internship_mode": "Remote",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://vtu.internyet.in/",
    }

    try:
        response = requests.get(API_URL, params=params, headers=headers, timeout=15)
        response.raise_for_status()
        data = response.json()

        items = []
        total_available = 0
        if isinstance(data, dict):
            meta = data.get("meta")
            if isinstance(meta, dict):
                pagination = meta.get("pagination")
                if isinstance(pagination, dict):
                    total_available = int(pagination.get("total") or 0)

            raw_data = data.get("data")
            if isinstance(raw_data, list):
                items = raw_data
            elif isinstance(raw_data, dict) and isinstance(raw_data.get("data"), list):
                items = raw_data["data"]
            else:
                raise ValueError("Unexpected API response structure.")
        else:
            raise ValueError("Unexpected API response type.")

        with status_lock:
            monitor_status["last_error"] = None

        return items, (total_available or len(items))
    except Exception as e:
        logger.error(f"Error fetching from VTU API: {e}")
        with status_lock:
            monitor_status["errors_count"] += 1
            monitor_status["last_error"] = str(e)
        return [], None


def update_dashboard_snapshot(items, known_ids, total_available):
    """Update shared state displayed by the Flask dashboard and /health."""
    now_str = datetime.now(IST).strftime("%Y-%m-%d %I:%M:%S %p IST")
    recent = [format_internship_fields(item) for item in items[:5]]

    with status_lock:
        monitor_status["last_check_time"] = now_str
        monitor_status["total_tracked"] = len(known_ids)
        if total_available is not None:
            monitor_status["total_available"] = total_available
        if recent:
            first = recent[0]
            monitor_status["latest_internship"] = f"{first['title']} ({first['company']})"
            monitor_status["recent_internships"] = recent


def build_email_content(new_internships):
    """
    Constructs both plain text and HTML versions of the email alert.
    """
    count = len(new_internships)
    subject = f"🚨 VTU Internship Alert: {count} New Free/Remote Listing{'s' if count > 1 else ''} Found!"

    text_lines = [
        "🚨 A new internship update was detected on the VTU Portal!",
        "",
        f"Portal Filter: {PORTAL_URL}",
        "",
        f"--- New Listings ({count}) ---",
    ]

    items_html = ""
    for raw_item in new_internships:
        item = format_internship_fields(raw_item)
        text_desc = item["description"]
        if len(text_desc) > 200:
            text_desc = text_desc[:200] + "..."

        text_lines.append(f"\n• {item['title']}")
        text_lines.append(f"  Company:   {item['company']}")
        text_lines.append(f"  Mode/Type: {item['work_mode']} | {item['type']}")
        text_lines.append(f"  Duration:  {item['duration']} | Positions: {item['positions']}")
        text_lines.append(f"  Deadline:  {item['deadline']}")
        text_lines.append(f"  Apply:     {item['url']}")
        if text_desc:
            text_lines.append(f"  Details:   {text_desc}")

        html_desc = item["description"]
        if len(html_desc) > 250:
            html_desc = html_desc[:250] + "..."

        esc_title = html.escape(item["title"])
        esc_company = html.escape(item["company"])
        esc_mode = html.escape(item["work_mode"])
        esc_type = html.escape(item["type"])
        esc_duration = html.escape(item["duration"])
        esc_positions = html.escape(item["positions"])
        esc_deadline = html.escape(item["deadline"])
        esc_url = html.escape(item["url"], quote=True)
        esc_desc = html.escape(html_desc)

        items_html += f"""
        <div style="border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 16px; background-color: #ffffff;">
            <h3 style="margin: 0 0 8px 0; color: #1e3a8a; font-size: 18px;">{esc_title}</h3>
            <p style="margin: 4px 0; color: #475569; font-weight: bold;">🏢 Company: <span style="color: #0f172a;">{esc_company}</span></p>
            <p style="margin: 4px 0; color: #475569;">📍 Mode: <span style="color: #059669; font-weight: 600;">{esc_mode}</span> | 💰 Type: <span style="color: #2563eb; font-weight: 600;">{esc_type}</span></p>
            <p style="margin: 4px 0; color: #475569;">⏳ Duration: {esc_duration} | 👥 Positions: {esc_positions} | 📅 Deadline: {esc_deadline}</p>
            {f'<p style="margin: 8px 0; font-size: 14px; color: #64748b; line-height: 1.4;">{esc_desc}</p>' if esc_desc else ''}
            <div style="margin-top: 12px;">
                <a href="{esc_url}" style="background-color: #2563eb; color: #ffffff; padding: 8px 16px; text-decoration: none; border-radius: 6px; font-weight: bold; display: inline-block;">View &amp; Apply &rarr;</a>
            </div>
        </div>
        """

    text_body = "\n".join(text_lines)

    html_body = f"""
    <!DOCTYPE html>
    <html>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background-color: #f8fafc; padding: 20px; color: #1e293b;">
        <div style="max-width: 600px; margin: 0 auto; background-color: #ffffff; border-radius: 10px; padding: 24px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1);">
            <div style="border-bottom: 2px solid #3b82f6; padding-bottom: 12px; margin-bottom: 20px;">
                <h1 style="color: #1e40af; margin: 0; font-size: 22px;">🚨 New VTU Internship Alert!</h1>
                <p style="margin: 4px 0 0 0; color: #64748b; font-size: 14px;">Found {count} new internship posting{'s' if count > 1 else ''} on the VTU Portal.</p>
            </div>
            {items_html}
            <div style="margin-top: 24px; padding-top: 16px; border-top: 1px solid #e2e8f0; font-size: 12px; color: #94a3b8; text-align: center;">
                <p>Sent by VTU Internship Monitor. <a href="{html.escape(PORTAL_URL, quote=True)}">Open Portal Filter</a></p>
            </div>
        </div>
    </body>
    </html>
    """

    return subject, text_body, html_body


def send_email_alert(new_internships):
    """
    Sends an instant email alert via Gmail SMTP SSL.
    """
    if SENDER_EMAIL.lower() in PLACEHOLDER_EMAILS or SENDER_PASSWORD.lower() in PLACEHOLDER_PASSWORDS:
        logger.warning(
            "⚠️  Gmail credentials not configured! Please set SENDER_EMAIL and SENDER_PASSWORD in your .env or environment variables."
        )
        logger.info(f"Notification would have been sent to: {RECIPIENT_EMAIL}")
        return False

    subject, text_body, html_body = build_email_content(new_internships)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECIPIENT_EMAIL
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
            server.login(SENDER_EMAIL, SENDER_PASSWORD)
            server.send_message(msg)
        logger.info(f"✅ Instant email alert sent successfully to {RECIPIENT_EMAIL} ({len(new_internships)} new listing(s))")
        with status_lock:
            monitor_status["total_alerts_sent"] += 1
        return True
    except Exception as e:
        logger.error(f"❌ Failed to send email via SMTP: {e}")
        return False


def run_monitor(single_run=False):
    """
    Background worker loop. Polls VTU internships at CHECK_INTERVAL seconds.
    """
    logger.info("=" * 60)
    logger.info("🚀 Starting VTU Internship Monitor Background Thread")
    logger.info(f"📍 API Endpoint  : {API_URL}")
    logger.info(f"📍 Target Portal : {PORTAL_URL}")
    logger.info(f"📧 Recipient     : {RECIPIENT_EMAIL}")
    logger.info(f"⏱️  Interval      : Every {CHECK_INTERVAL} seconds")
    logger.info("=" * 60)

    known_ids, baseline_initialized = load_known_ids()
    if baseline_initialized:
        logger.info(f"Loaded {len(known_ids)} previously seen internship ID(s) from {STATE_FILE.name}.")

    # Initial sync
    initial_items, total_available = fetch_latest_internships()
    if initial_items:
        initial_ids = {item["id"] for item in initial_items if "id" in item}
        if not baseline_initialized:
            known_ids = initial_ids
            baseline_initialized = True
            save_known_ids(known_ids)
            logger.info(f"Initial sync complete: tracking {len(known_ids)} existing internships ({total_available} total on VTU).")
        else:
            new_ids = initial_ids - known_ids
            if new_ids:
                new_items = [item for item in initial_items if item.get("id") in new_ids]
                logger.info(f"🔔 Found {len(new_items)} new internship(s) since last run!")
                if send_email_alert(new_items):
                    known_ids.update(new_ids)
                    save_known_ids(known_ids)
            else:
                logger.info(f"Initial sync complete: no new internships since last run ({total_available} total on VTU).")

        first = format_internship_fields(initial_items[0])
        logger.info(f"Latest listing: [{initial_items[0].get('id')}] {first['title']} ({first['company']})")
    else:
        logger.warning("Initial sync returned no internships. Will retry without sending false alerts.")

    update_dashboard_snapshot(initial_items, known_ids, total_available)

    if single_run:
        logger.info("Single run flag set. Exiting background loop.")
        return

    while True:
        try:
            time.sleep(CHECK_INTERVAL)
            current_items, total_available = fetch_latest_internships()
            if not current_items:
                continue

            current_ids = {item["id"] for item in current_items if "id" in item}

            # If initial sync had failed, establish baseline on the first successful fetch
            if not baseline_initialized:
                known_ids = current_ids
                baseline_initialized = True
                save_known_ids(known_ids)
                update_dashboard_snapshot(current_items, known_ids, total_available)
                logger.info(f"Baseline sync complete after retry: tracking {len(known_ids)} existing internships.")
                continue

            # Check for brand new internship IDs
            new_ids = current_ids - known_ids
            if new_ids:
                new_items = [item for item in current_items if item.get("id") in new_ids]
                logger.info(f"🔔 CHANGE DETECTED! Found {len(new_items)} new internship(s)!")
                for item in new_items:
                    logger.info(f"  + [{item.get('id')}] {item.get('title')}")

                if send_email_alert(new_items):
                    known_ids.update(new_ids)
                    save_known_ids(known_ids)
                else:
                    logger.warning("Alert email failed; keeping new ID(s) unmarked so the next poll retries.")

            update_dashboard_snapshot(current_items, known_ids, total_available)

        except Exception as e:
            logger.error(f"Unexpected error in monitor loop: {e}")
            time.sleep(10)


def send_test_email():
    """
    Send a test notification with mock data to verify Gmail SMTP setup.
    """
    logger.info(f"Sending test alert to {RECIPIENT_EMAIL} using {SENDER_EMAIL}...")
    sample_data = [{
        "id": 99999,
        "title": "Software Engineering Intern (Test Alert)",
        "company": {"name": "Test Technologies"},
        "slug": "test-internship",
        "type": "Free",
        "work_mode": "Remote",
        "duration": "3 month",
        "total_positions": 10,
        "deadline": datetime.now(IST).strftime("%Y-%m-%d"),
        "description": "This is a test notification from VTU Internship Monitor confirming your Gmail SMTP setup is working correctly."
    }]
    if send_email_alert(sample_data):
        logger.info("🎉 Test email succeeded! Your email configuration is working.")
    else:
        logger.warning("Test email failed or credentials are missing. Check logs above.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VTU Internship Monitor")
    parser.add_argument("--test-email", action="store_true", help="Send a test email to verify credentials")
    parser.add_argument("--once", action="store_true", help="Run a single fetch check and exit without starting Flask")
    parser.add_argument("--no-server", action="store_true", help="Run monitor in main thread without starting Flask web server")
    args = parser.parse_args()

    if args.test_email:
        send_test_email()
    elif args.once:
        run_monitor(single_run=True)
    elif args.no_server:
        run_monitor(single_run=False)
    else:
        # Start background monitor in a daemon thread
        monitor_thread = threading.Thread(target=run_monitor, daemon=True)
        monitor_thread.start()

        # Run Flask web server to satisfy Render's port binding requirement
        logger.info(f"🌐 Starting Flask web server on port {PORT} for Render port binding...")
        app.run(host="0.0.0.0", port=PORT)
