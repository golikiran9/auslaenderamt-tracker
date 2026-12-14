import os
import re
import time
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

URL = "https://auslaenderamt-monitor.de/"
OFFICIAL_URL = "https://termine.staedteregion-aachen.de/auslaenderamt/?rs"
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
IS_MANUAL = os.environ.get("IS_MANUAL", "false").lower() == "true"
RUN_ONCE = os.environ.get("RUN_ONCE", "false").lower() == "true"
DEDUP_ALERTS = os.environ.get("DEDUP_ALERTS", "false").lower() == "true"

DEFAULT_DEADLINE_STR = os.environ.get("TARGET_DEADLINE", "2027-01-22").strip()
TARGET_CITY = os.environ.get("TARGET_CITY", "Aachen").strip()
TARGET_LOCATION = os.environ.get("TARGET_LOCATION", "").strip()

GH_PAT = os.environ.get("GH_PAT")
GITHUB_REPO = os.environ.get("GITHUB_REPO")

DEFAULT_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", "20"))
BATCH_DURATION_SECONDS = int(os.environ.get("BATCH_DURATION_SECONDS", "540"))


def get_github_variable(var_name: str, fallback: str) -> str:
    """Reads a GitHub Repository Variable live via API, falling back to env/default."""
    if GH_PAT and GITHUB_REPO:
        api_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/variables/{var_name}"
        headers = {
            "Authorization": f"Bearer {GH_PAT}",
            "Accept": "application/vnd.github+json",
        }
        try:
            resp = requests.get(api_url, headers=headers, timeout=10)
            if resp.status_code == 200:
                val = str(resp.json().get("value", "")).strip()
                if val:
                    return val
        except Exception:
            pass
    return fallback


def get_live_interval_seconds() -> int:
    raw = get_github_variable("POLL_INTERVAL_SECONDS", str(DEFAULT_INTERVAL))
    try:
        return max(10, int(raw))
    except ValueError:
        return max(10, DEFAULT_INTERVAL)


def get_live_deadline() -> tuple[datetime | None, str]:
    deadline_str = get_github_variable("TARGET_DEADLINE", DEFAULT_DEADLINE_STR)
    try:
        return datetime.strptime(deadline_str, "%Y-%m-%d"), deadline_str
    except ValueError:
        return None, deadline_str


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
    try:
        resp = requests.post(api_url, data=payload, timeout=15)
        if not resp.ok:
            print(f"Telegram API error ({resp.status_code}): {resp.text}")
    except Exception as e:
        print(f"Telegram request failed: {e}")


def parse_candidate_date(raw: str, default_year: int) -> datetime | None:
    raw = raw.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass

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


def check_page(page, deadline_dt: datetime, deadline_str: str, last_alerted: tuple[str, ...] | None = None) -> tuple[str, ...] | None:
    page.goto(URL, wait_until="domcontentloaded", timeout=20000)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.wait_for_timeout(800)

    selects = page.locator("select")
    for i in range(selects.count()):
        sel = selects.nth(i)
        options_text = sel.inner_text()
        if TARGET_CITY and TARGET_CITY.lower() in options_text.lower():
            if select_matching_option(sel, TARGET_CITY):
                page.wait_for_timeout(400)
        if TARGET_LOCATION and TARGET_LOCATION.lower() in options_text.lower():
            if select_matching_option(sel, TARGET_LOCATION):
                page.wait_for_timeout(400)

    body_text = page.inner_text("body")
    found_dates = extract_dates_before_deadline(body_text, deadline_dt)
    current_tuple = tuple(found_dates)

    if found_dates:
        should_send = (not DEDUP_ALERTS) or (current_tuple != last_alerted)
        if should_send:
            formatted_dates = "\n".join([f"• **{d}**" for d in found_dates])
            msg = (
                f"🚨 *Ausländeramt Appointment Available!*\n\n"
                f"📍 **Target:** {TARGET_CITY} ({TARGET_LOCATION or 'All Locations'})\n"
                f"📅 **Available before {deadline_dt.strftime('%d.%m.%Y')}:**\n"
                f"{formatted_dates}\n\n"
                f"[👉 Open Ausländeramt Monitor]({URL})\n\n"
                f"[👉 Open Aachen Ausländeramt Page]({OFFICIAL_URL})"
            )
            send_telegram_message(msg)
            print(f"Alert sent! Dates found before {deadline_str}: {found_dates}")
        else:
            print(f"Loop check: Same dates already alerted ({found_dates}). Skipping duplicate alert.")
        return current_tuple
    else:
        if IS_MANUAL or RUN_ONCE:
            send_telegram_message(
                f"❌ No appointments found for **{TARGET_CITY} ({TARGET_LOCATION or 'All'})** "
                f"before **{deadline_dt.strftime('%d.%m.%Y')}**."
            )
            print(f"Single check: No qualifying appointments found before {deadline_str}.")
        else:
            print(f"Loop check: No appointments before {deadline_str}.")
        return None


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()
        page.set_default_timeout(12000)

        try:
            if RUN_ONCE or IS_MANUAL:
                deadline_dt, deadline_str = get_live_deadline()
                if not deadline_dt:
                    err = f"⚠️ Invalid `TARGET_DEADLINE` format: `{deadline_str}`. Must be `YYYY-MM-DD`."
                    print(err)
                    send_telegram_message(err)
                    return
                check_page(page, deadline_dt, deadline_str)
            else:
                last_alerted = None
                start_time = time.monotonic()
                while (time.monotonic() - start_time) < BATCH_DURATION_SECONDS:
                    cycle_start = time.monotonic()
                    deadline_dt, deadline_str = get_live_deadline()
                    if not deadline_dt:
                        print(f"⚠️ Invalid live TARGET_DEADLINE `{deadline_str}`, skipping cycle.")
                    else:
                        try:
                            last_alerted = check_page(page, deadline_dt, deadline_str, last_alerted)
                        except Exception as cycle_err:
                            print(f"⚠️ Cycle error (continuing loop): {cycle_err}")

                    interval = get_live_interval_seconds()
                    elapsed = time.monotonic() - cycle_start
                    sleep_for = max(1.0, interval - elapsed)
                    remaining = BATCH_DURATION_SECONDS - (time.monotonic() - start_time)
                    if remaining <= 1.0:
                        break
                    print(f"Sleeping {sleep_for:.1f}s (interval={interval}s, deadline={deadline_str})...")
                    time.sleep(min(sleep_for, remaining))
        except Exception as e:
            err_msg = f"⚠️ Error checking Ausländeramt Monitor: `{e}`"
            print(err_msg)
            if IS_MANUAL or RUN_ONCE:
                send_telegram_message(err_msg)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
