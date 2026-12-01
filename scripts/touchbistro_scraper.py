"""Download daily TouchBistro "Sales Dashboard" CSVs into data/reports/.

    pip install -r requirements-scraper.txt
    python -m scripts.touchbistro_scraper --start 2026-11-01 --end 2026-11-29
    python -m scripts.touchbistro_scraper --yesterday --gcs-bucket burgertone   # also upload

Reads TOUCHBISTRO_USERNAME / TOUCHBISTRO_PASSWORD from .env (never commit it).
Days that already have a file are skipped. Selenium 4.6+ downloads the right
ChromeDriver by itself, so webdriver-manager is no longer needed.

Note: the page selectors below come from the 2025 version of this script and
TouchBistro may have changed its admin UI since. If a step times out, a
screenshot is saved next to the log to show where it stopped.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORT_URL = "https://admin.touchbistro.com/venue-management/bases/{venue}/reports/dashboard/sales-dashboard"
log = logging.getLogger("touchbistro")


class TouchBistroScraper:
    def __init__(self, download_dir: Path, headless: bool = False, venue_id: str = "36232"):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.support.ui import WebDriverWait

        self.download_dir = download_dir.resolve()
        self.download_dir.mkdir(parents=True, exist_ok=True)
        options = Options()
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1400,1000")
        options.add_experimental_option("prefs", {
            "download.default_directory": str(self.download_dir),
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "profile.default_content_setting_values.automatic_downloads": 1,
        })
        self.driver = webdriver.Chrome(options=options)
        self.wait = WebDriverWait(self.driver, 30)
        self.base_url = REPORT_URL.format(venue=venue_id)

    def login(self, username: str, password: str) -> None:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC

        self.driver.get("https://login.touchbistro.com")
        self.wait.until(EC.presence_of_element_located((By.ID, "okta-signin-username"))).send_keys(username)
        self.wait.until(EC.presence_of_element_located((By.ID, "okta-signin-password"))).send_keys(password)
        self.wait.until(EC.element_to_be_clickable((By.ID, "okta-signin-submit"))).click()
        self.wait.until(lambda d: "admin.touchbistro.com" in d.current_url)
        log.info("logged in")

    def download_day(self, day: date) -> Path:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC

        ds = day.isoformat()
        for old in self.download_dir.glob("*.csv"):
            old.unlink()
        self.driver.get(f"{self.base_url}?start={ds}&end={ds}")
        self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "[data-pw='dashboard-table']")))
        menu = self.wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "[data-pw='reports-options-dropdown']")))
        self.driver.execute_script("arguments[0].click();", menu)
        download = self.wait.until(EC.presence_of_element_located((By.XPATH, "//li[.//*[contains(text(), 'Download')]]")))
        self.driver.execute_script("arguments[0].click();", download)
        csv_option = self.wait.until(EC.presence_of_element_located((By.XPATH, "//p[contains(text(), 'CSV')]/..")))
        self.driver.execute_script("arguments[0].click();", csv_option)

        deadline = time.time() + 45
        while time.time() < deadline:
            done = [p for p in self.download_dir.glob("*.csv") if not p.name.endswith(".crdownload")]
            if done:
                return done[0]
            time.sleep(1)
        raise TimeoutError(f"no CSV downloaded for {ds}")

    def screenshot(self, name: str) -> None:
        try:
            self.driver.save_screenshot(str(PROJECT_ROOT / f"{name}.png"))
        except Exception:
            pass

    def close(self) -> None:
        self.driver.quit()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--yesterday", action="store_true", help="just download yesterday")
    ap.add_argument("--out", type=Path, default=PROJECT_ROOT / "data" / "reports")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--venue", default=os.getenv("TOUCHBISTRO_VENUE_ID", "36232"))
    ap.add_argument("--gcs-bucket", default=os.getenv("GCS_BUCKET"), help="also upload to gs://BUCKET/reports/")
    args = ap.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(PROJECT_ROOT / "scraper.log")])
    user, password = os.getenv("TOUCHBISTRO_USERNAME"), os.getenv("TOUCHBISTRO_PASSWORD")
    if not user or not password:
        sys.exit("Set TOUCHBISTRO_USERNAME and TOUCHBISTRO_PASSWORD in .env")
    if args.yesterday:
        args.start = args.end = date.today() - timedelta(days=1)
    if not args.start or not args.end:
        sys.exit("Give --start and --end (YYYY-MM-DD), or --yesterday")

    bucket = None
    if args.gcs_bucket:
        from google.cloud import storage
        bucket = storage.Client().bucket(args.gcs_bucket)

    args.out.mkdir(parents=True, exist_ok=True)
    scraper = TouchBistroScraper(PROJECT_ROOT / "data" / "downloads", headless=args.headless, venue_id=args.venue)
    ok = failed = skipped = 0
    try:
        scraper.login(user, password)
        day = args.start
        while day <= args.end:
            target = args.out / f"{day.isoformat()}.csv"
            if target.exists():
                skipped += 1
            else:
                try:
                    shutil.move(scraper.download_day(day), target)
                    if bucket is not None:
                        bucket.blob(f"reports/{target.name}").upload_from_filename(target)
                    log.info("saved %s", target.name)
                    ok += 1
                except Exception as exc:
                    log.error("%s failed: %s", day, exc)
                    scraper.screenshot(f"error_screenshot_{day}")
                    failed += 1
                time.sleep(2)
            day += timedelta(days=1)
    finally:
        scraper.close()
    log.info("done at %s: %d downloaded, %d skipped (already had), %d failed", datetime.now(), ok, skipped, failed)


if __name__ == "__main__":
    main()
