import os
import re
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

# ==========================================
# CONFIGURATION
# ==========================================
MonitorPageURL = "https://auslaenderamt-monitor.de/"
AachenAusländeramtURL = "https://termine.staedteregion-aachen.de/auslaenderamt/?rs"
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
IS_MANUAL = os.environ.get("IS_MANUAL", "false").lower() == "true"

DEADLINE_STR = os.environ.get("TARGET_DEADLINE", "2027-01-22").strip()
TARGET_CITY = os.environ.get("TARGET_CITY", "Aachen").strip()
TARGET_LOCATION = os.environ.get("TARGET_LOCATION", "").strip()


def send_telegram_message(message: str):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        print("Missing TELEGRAM_TOKEN or CHAT_ID. Skipping notification.")
        return

    api_url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "Markdown",
        "disable_web_page_preview": True,
    }
    requests.post(api_url, data=payload, timeout=15)


def parse_candidate_date(raw: str, default_year: int) -> datetime | None:
    raw = raw.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass

    # Handle DD.MM. (infer year: current year, or next year if month is earlier than current month)
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.?", raw)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        now = datetime.now()
        year = default_year
        if month < now.month or (month == now.month and day < now.day):
            year = default_year + 1
        try:
            return datetime(year, month, day)
        except ValueError:
            return None

    return None


def extract_dates_before_deadline(text_content: str, deadline: datetime) -> list[str]:
    """Extracts dates from rendered text and returns those strictly before the deadline."""
    patterns = [
        r"\b\d{2}\.\d{2}\.\d{4}\b",
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{2}/\d{2}/\d{4}\b",
        r"\b\d{1,2}\.\d{1,2}\.(?!\d)",
    ]
    candidates = set()
    for pat in patterns:
        for match in re.findall(pat, text_content):
            candidates.add(match)

    valid_dates = []
    today = datetime.now().date()

    for raw_date in sorted(candidates):
        parsed = parse_candidate_date(raw_date, datetime.now().year)
        if parsed and today <= parsed.date() < deadline.date():
            valid_dates.append(parsed.strftime("%d.%m.%Y"))

    return sorted(set(valid_dates), key=lambda d: datetime.strptime(d, "%d.%m.%Y"))


def select_matching_option(locator, target_text: str) -> bool:
    """Selects an <option> whose label contains target_text (case-insensitive)."""
    options = locator.locator("option")
    for idx in range(options.count()):
        opt = options.nth(idx)
        opt_label = (opt.inner_text() or "").strip()
        opt_value = opt.get_attribute("value")
        if target_text.lower() in opt_label.lower():
            if opt_value is not None:
                locator.select_option(value=opt_value)
            else:
                locator.select_option(label=opt_label)
            return True
    return False


def main():
    try:
        deadline_dt = datetime.strptime(DEADLINE_STR, "%Y-%m-%d")
    except ValueError:
        err = f"⚠️ Invalid `TARGET_DEADLINE` format: `{DEADLINE_STR}`. Must be `YYYY-MM-DD`."
        print(err)
        if IS_MANUAL:
            send_telegram_message(err)
        return

    found_dates = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()

        try:
            page.goto(URL, wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(5000)

            # Try <select> dropdowns if present
            selects = page.locator("select")
            for i in range(selects.count()):
                sel = selects.nth(i)
                options_text = sel.inner_text()
                if TARGET_CITY and TARGET_CITY.lower() in options_text.lower():
                    if select_matching_option(sel, TARGET_CITY):
                        page.wait_for_timeout(1500)
                if TARGET_LOCATION and TARGET_LOCATION.lower() in options_text.lower():
                    if select_matching_option(sel, TARGET_LOCATION):
                        page.wait_for_timeout(1500)

            body_text = page.inner_text("body")
            print("--- RENDERED PAGE TEXT PREVIEW ---")
            print(body_text[:2500])
            print("--- END PREVIEW ---")

            found_dates = extract_dates_before_deadline(body_text, deadline_dt)

        except Exception as e:
            err_msg = f"⚠️ Error checking Ausländeramt Monitor: `{e}`"
            print(err_msg)
            if IS_MANUAL:
                send_telegram_message(err_msg)
            browser.close()
            return

        browser.close()

    if found_dates:
        formatted_dates = "\n".join([f"• **{d}**" for d in found_dates])
        msg = (
            f"🚨 *Ausländeramt Appointment Available!*\n\n"
            f"📍 **Target:** {TARGET_CITY} ({TARGET_LOCATION or 'All Locations'})\n"
            f"📅 **Available before {deadline_dt.strftime('%d.%m.%Y')}:**\n"
            f"{formatted_dates}\n\n"
            f"[👉 Open Ausländeramt Monitor]({MonitorPageURL})"
            f"[👉 Open Aachen Ausländeramt Page]({AachenAusländeramtURL})"
        )
        send_telegram_message(msg)
        print(f"Alert sent! Dates found: {found_dates}")
    else:
        if IS_MANUAL:
            send_telegram_message(
                f"❌ No appointments found for **{TARGET_CITY} ({TARGET_LOCATION or 'All'})** "
                f"before **{deadline_dt.strftime('%d.%m.%Y')}**."
            )
            print("Manual check: No qualifying appointments found.")
        else:
            print(f"Cron run: No appointments before {DEADLINE_STR}. Staying silent.")


if __name__ == "__main__":
    main()
