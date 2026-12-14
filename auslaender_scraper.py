import os
import re
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

# ==========================================
# CONFIGURATION
# ==========================================
URL = "https://auslaenderamt-monitor.de/"
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
IS_MANUAL = os.environ.get("IS_MANUAL", "false").lower() == "true"

# Read dynamic variables from GitHub Actions
DEADLINE_STR = os.environ.get("TARGET_DEADLINE", "2027-01-22").strip()
TARGET_CITY = os.environ.get("TARGET_CITY", "Aachen").strip()
# e.g., "Hauptbahnhof (Non-student)", "Super C", or leave empty for all locations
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


def extract_dates_before_deadline(text_content: str, deadline: datetime) -> list[str]:
    """Finds DD.MM.YYYY dates in rendered text strictly between today and the deadline."""
    matches = re.findall(r"\b(\d{2}\.\d{2}\.\d{4})\b", text_content)
    valid_dates = []
    today = datetime.now().date()

    for date_str in sorted(set(matches)):
        try:
            parsed_date = datetime.strptime(date_str, "%d.%m.%Y").date()
            if today <= parsed_date < deadline.date():
                valid_dates.append(date_str)
        except ValueError:
            continue

    return valid_dates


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
            # Wait for client-side API / WebSocket data to populate
            page.wait_for_timeout(4000)

            # Filter by City / Location if <select> dropdowns exist on the page
            selects = page.locator("select")
            for i in range(selects.count()):
                sel = selects.nth(i)
                options_text = sel.inner_text()
                if TARGET_CITY and TARGET_CITY.lower() in options_text.lower():
                    if select_matching_option(sel, TARGET_CITY):
                        page.wait_for_timeout(2000)
                if TARGET_LOCATION and TARGET_LOCATION.lower() in options_text.lower():
                    if select_matching_option(sel, TARGET_LOCATION):
                        page.wait_for_timeout(2000)

            body_text = page.inner_text("body")
            # Narrow text block to target location if page renders multiple locations together
            if TARGET_LOCATION and TARGET_LOCATION.lower() in body_text.lower():
                lines = body_text.splitlines()
                filtered_lines = [
                    line
                    for idx, line in enumerate(lines)
                    if TARGET_LOCATION.lower() in line.lower()
                    or (idx > 0 and TARGET_LOCATION.lower() in lines[idx - 1].lower())
                    or (idx + 1 < len(lines) and TARGET_LOCATION.lower() in lines[idx + 1].lower())
                ]
                search_text = "\n".join(filtered_lines) if filtered_lines else body_text
            else:
                search_text = body_text

            found_dates = extract_dates_before_deadline(search_text, deadline_dt)

        except Exception as e:
            err_msg = f"⚠️ Error checking Ausländeramt Monitor: `{e}`"
            print(err_msg)
            if IS_MANUAL:
                send_telegram_message(err_msg)
            browser.close()
            return

        browser.close()

    # --- Notification Logic ---
    if found_dates:
        formatted_dates = "\n".join([f"• **{d}**" for d in found_dates])
        msg = (
            f"🚨 *Ausländeramt Appointment Available!*\n\n"
            f"📍 **Location:** {TARGET_CITY} ({TARGET_LOCATION or 'All Locations'})\n"
            f"📅 **Available before {deadline_dt.strftime('%d.%m.%Y')}:**\n"
            f"{formatted_dates}\n\n"
            f"[👉 Open Ausländeramt Monitor]({URL})"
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
