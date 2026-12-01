"""Download daily item sales from TouchBistro into data/reports/ (one CSV per day).

    pip install -r requirements-scraper.txt
    python -m scripts.touchbistro_scraper --yesterday
    python -m scripts.touchbistro_scraper --start 2026-11-01 --end 2026-11-29 [--overwrite]

Signs in with TOUCHBISTRO_USERNAME / TOUCHBISTRO_PASSWORD from .env (never
commit it), or pass --manual-login to type them yourself in the Chrome window.
Days that already have a file are skipped unless --overwrite.

Why not the Sales Dashboard CSV any more: that export only lists the **top 20**
menu items per day, so 15-25% of units (the slower sellers) were silently
missing from every day the old scraper saved. This version reads TouchBistro's
"Sales by Menu Item" report data, which has every item and whose totals match
the day's official sales total; each day is checked against that total.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ADMIN = "https://admin.touchbistro.com"
API = "/api/frontend/report/v1/venues/{venue}/reports/"
COLUMNS = ["item_name", "quantity", "sales", "gross_sales", "void_quantity", "menu_group", "sales_category"]
log = logging.getLogger("touchbistro")


def day_window(day: date) -> str:
    """TouchBistro's reports take [start, end) as Unix seconds; the dashboard uses UTC midnights."""
    start = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
    return f"start={start}&end={start + 86400}"


def save_day(out_dir: Path, day: date, items: list[dict]) -> Path:
    """Write one day as a plain table. A header-only file means the restaurant was closed."""
    path = out_dir / f"{day.isoformat()}.csv"
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        for x in sorted(items, key=lambda x: -float(x["net_revenue"] or 0)):
            if float(x["menu_item_quantity"] or 0) == 0 and float(x["net_revenue"] or 0) == 0:
                continue
            w.writerow([x["menu_item_name"], x["menu_item_quantity"], x["net_revenue"], x["gross_revenue"],
                        x.get("menu_item_void_quantity", "0"), x.get("menu_group_name", ""), x.get("sales_category_name", "")])
    return path


def check_total(day: date, items: list[dict], first_glance: list[dict]) -> str | None:
    official = float((first_glance or [{}])[0].get("sales_revenue") or 0)
    ours = sum(float(x["net_revenue"] or 0) for x in items)
    if abs(official - ours) > 0.05:
        return f"{day}: items add up to ${ours:,.2f} but TouchBistro's total is ${official:,.2f}"
    return None


class TouchBistro:
    def __init__(self, headless: bool = False, venue_id: str = "36232"):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.support.ui import WebDriverWait

        options = Options()
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1300,900")
        self.driver = webdriver.Chrome(options=options)  # Selenium 4.6+ fetches the driver itself
        self.driver.set_script_timeout(60)
        self.wait = WebDriverWait(self.driver, 30)
        self.venue = venue_id

    def login(self, username: str | None, password: str | None) -> None:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        self.driver.get(f"{ADMIN}/venue-management/bases/{self.venue}/reports/library")
        if username and password:
            self.wait.until(EC.presence_of_element_located((By.ID, "okta-signin-username"))).send_keys(username)
            self.wait.until(EC.presence_of_element_located((By.ID, "okta-signin-password"))).send_keys(password)
            self.wait.until(EC.element_to_be_clickable((By.ID, "okta-signin-submit"))).click()
        else:
            print("Sign in to TouchBistro in the Chrome window (waiting up to 5 minutes)...")
        WebDriverWait(self.driver, 300).until(lambda d: d.current_url.startswith(ADMIN))
        log.info("signed in")

    def get(self, report: str, day: date):
        url = API.format(venue=self.venue) + f"{report}?{day_window(day)}"
        result = self.driver.execute_async_script(
            """const [url, done] = arguments;
               fetch(url, {credentials: 'include'})
                 .then(r => r.ok ? r.json().then(j => done({ok: j})) : done({err: 'HTTP ' + r.status}))
                 .catch(e => done({err: String(e)}));""",
            url,
        )
        if "err" in result:
            raise RuntimeError(f"{report} {day}: {result['err']}")
        return result["ok"]

    def close(self) -> None:
        self.driver.quit()


def main() -> None:
    from dotenv import load_dotenv

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--yesterday", action="store_true", help="just yesterday")
    ap.add_argument("--out", type=Path, default=PROJECT_ROOT / "data" / "reports")
    ap.add_argument("--overwrite", action="store_true", help="re-download days that already have a file")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--manual-login", action="store_true", help="sign in yourself instead of using .env")
    ap.add_argument("--venue", default=os.getenv("TOUCHBISTRO_VENUE_ID", "36232"))
    args = ap.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(PROJECT_ROOT / "scraper.log")])
    user, password = os.getenv("TOUCHBISTRO_USERNAME"), os.getenv("TOUCHBISTRO_PASSWORD")
    if not args.manual_login and not (user and password):
        sys.exit("Set TOUCHBISTRO_USERNAME and TOUCHBISTRO_PASSWORD in .env, or use --manual-login")
    if args.yesterday:
        args.start = args.end = date.today() - timedelta(days=1)
    if not args.start or not args.end:
        sys.exit("Give --start and --end (YYYY-MM-DD), or --yesterday")

    args.out.mkdir(parents=True, exist_ok=True)
    tb = TouchBistro(headless=args.headless and not args.manual_login, venue_id=args.venue)
    saved = skipped = 0
    problems: list[str] = []
    try:
        tb.login(None if args.manual_login else user, None if args.manual_login else password)
        day = args.start
        while day <= args.end:
            if (args.out / f"{day.isoformat()}.csv").exists() and not args.overwrite:
                skipped += 1
            else:
                try:
                    items = tb.get("sales-by-menu-item", day)
                    problem = check_total(day, items, tb.get("dashboard-first-glance", day))
                    save_day(args.out, day, items)
                    saved += 1
                    if problem:
                        problems.append(problem)
                        log.warning(problem)
                except Exception as exc:
                    problems.append(f"{day}: {exc}")
                    log.error("%s failed: %s", day, exc)
                time.sleep(0.3)
            day += timedelta(days=1)
    finally:
        tb.close()
    log.info("saved %d day(s), skipped %d existing, %d problem(s)", saved, skipped, len(problems))
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
