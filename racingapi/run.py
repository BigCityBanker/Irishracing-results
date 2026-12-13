"""Fetch UK and Irish results from The Racing API (theracingapi.com) into Supabase.

Usage:
  python -m racingapi.run --test       # one API call for yesterday, print a sample, no database
  python -m racingapi.run              # fill every unfinished day in the last 12 months,
                                       # and always re-fetch the last 2 days
Environment (GitHub secrets):
  RACING_API_USERNAME, RACING_API_PASSWORD   API login from theracingapi.com (Standard plan)
  DATABASE_URL                               Supabase session pooler connection string
"""
import argparse
import os
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

BASE = "https://api.theracingapi.com"
REGIONS = {"GB", "IRE"}
PAGE = 100            # API maximum
MIN_GAP = 0.3         # seconds between requests (limit is 5 per second)
DAYS_BACK = 364       # Standard plan: results up to 12 months back


class PlanError(Exception):
    pass


def note(level, msg):
    """Print a message and also show it as a GitHub annotation (readable without signing in)."""
    print(msg, flush=True)
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::{level}::{msg}".replace("\n", " "), flush=True)


class Api:
    def __init__(self, user, password):
        self.s = requests.Session()
        self.s.auth = (user, password)
        self.s.headers["User-Agent"] = "personal-results-archive/0.1"
        self.last = 0.0
        self.count = 0

    def get(self, path, params):
        for attempt in range(6):
            wait = self.last + MIN_GAP - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            try:
                r = self.s.get(BASE + path, params=params, timeout=60)
            except requests.RequestException as e:
                print(f"  network error: {e}; retrying in 30s", flush=True)
                time.sleep(30)
                continue
            self.count += 1
            if r.status_code == 200:
                return r.json()
            if r.status_code in (401, 403):
                raise PlanError(f"HTTP {r.status_code}: {r.text[:300]}")
            if r.status_code == 429 or r.status_code >= 500:
                print(f"  HTTP {r.status_code}; waiting {10 * (attempt + 1)}s", flush=True)
                time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {r.status_code} on {path} {params}: {r.text[:300]}")
        raise RuntimeError(f"gave up on {path} {params} after retries")

    def results_for_day(self, d):
        """All GB and IRE races for one day (fetches every page, keeps only UK/Irish)."""
        races, skip, total = {}, 0, None
        while total is None or skip < total:
            data = self.get("/v1/results", {"start_date": d.isoformat(), "end_date": d.isoformat(),
                                            "limit": PAGE, "skip": skip})
            total = data.get("total") or 0
            batch = data.get("results") or []
            for r in batch:
                if r.get("region") in REGIONS and r.get("date") == d.isoformat():
                    races[r["race_id"]] = r
            if not batch:
                break
            skip += PAGE
        return list(races.values())


    def results_today(self):
        """Today's GB and IRE results (Basic plan endpoint). Returns (date, races)."""
        races, skip, total = {}, 0, None
        while total is None or skip < total:
            data = self.get("/v1/results/today", {"limit": PAGE, "skip": skip})
            total = data.get("total") or 0
            batch = data.get("results") or []
            for r in batch:
                if r.get("region") in REGIONS:
                    races[r["race_id"]] = r
            if not batch:
                break
            skip += PAGE
        return list(races.values())


def credentials():
    u, p = os.environ.get("RACING_API_USERNAME"), os.environ.get("RACING_API_PASSWORD")
    if not u or not p:
        note("error", "RACING_API_USERNAME / RACING_API_PASSWORD are not set (add them as GitHub secrets)")
        sys.exit(1)
    return u, p


def uk_yesterday():
    return datetime.now(ZoneInfo("Europe/London")).date() - timedelta(days=1)


FIELDS = ["sp", "btn", "or", "rpr", "tsr", "performance_rating", "speed_rating", "comment", "time", "bsp"]


def field_counts(runners):
    return {k: sum(1 for ru in runners if str(ru.get(k) or "").strip() not in ("", "-", "–"))
            for k in FIELDS}


def run_test():
    api = Api(*credentials())
    y = uk_yesterday()
    has_rpr = False
    first = True
    for d in (y, y - timedelta(days=7), y - timedelta(days=60), y - timedelta(days=300)):
        try:
            races = api.results_for_day(d)
        except PlanError as e:
            note("notice", f"Past results refused ({e}); testing the Basic plan's today feed.")
            races = api.results_today()
            note("notice", f"Today feed OK: {len(races)} GB/IRE races so far today")
            return 0
        runners = [ru for r in races for ru in r.get("runners") or []]
        counts = field_counts(runners)
        note("notice", f"Test {d}: {len(races)} GB/IRE races, {len(runners)} runners; filled: "
                       + ", ".join(f"{k} {v}" for k, v in counts.items()))
        if races and first:
            first = False
            ru = (races[0].get("runners") or [{}])[0]
            note("notice", "Sample winner: " + " | ".join(
                f"{k}={ru.get(k)!r}" for k in ["horse"] + FIELDS))
        has_rpr = has_rpr or counts["rpr"] > 0 or counts["performance_rating"] > 0
    note("notice" if has_rpr else "error",
         "RPR present: " + ("yes" if has_rpr else "NO on any test day (check the plan)"))
    print("TEST PASSED" if has_rpr else "TEST FAILED")
    return 0 if has_rpr else 1


def run_today(api, conn):
    """Basic plan: only today's results are available. Saves them under their race dates."""
    from racingapi import db
    races = api.results_today()
    by_day = {}
    for r in races:
        by_day.setdefault(date.fromisoformat(r["date"]), []).append(r)
    if not by_day:
        note("notice", "Today feed: no UK/Irish results yet; nothing saved.")
        return 0
    for d, rs in sorted(by_day.items()):
        db.save_day(conn, d, rs)
        note("notice", f"Today feed: {d}: {len(rs)} races saved")
    return 0


def run_evening(max_hours):
    """Save today's results every 30 minutes until 23:50 UK time (works on Basic and above).

    The Basic plan only offers today's results, so the evening job is what keeps the
    database complete once past results are no longer available.
    """
    from racingapi import db
    url = os.environ.get("DATABASE_URL")
    if not url:
        note("error", "DATABASE_URL is not set (add it as a GitHub secret)")
        return 1
    api = Api(*credentials())
    deadline = time.time() + max_hours * 3600
    uk = ZoneInfo("Europe/London")
    stop_at = datetime.now(uk).replace(hour=23, minute=50, second=0, microsecond=0)
    if datetime.now(uk).hour < 6:
        note("warning", "Evening job started after midnight UK time; yesterday's late races "
                        "can only be filled from past results (Standard plan).")
        return 0
    while True:
        conn = db.connect(url)
        try:
            run_today(api, conn)
        except Exception as e:  # noqa: BLE001 - try again next round
            print(f"Round failed: {type(e).__name__}: {e}", flush=True)
        finally:
            conn.close()
        if datetime.now(uk) >= stop_at or time.time() + 1800 > deadline:
            break
        time.sleep(min(1800, max(60, (stop_at - datetime.now(uk)).total_seconds())))
    return 0


def run(start, end, redo_recent):
    from racingapi import db
    url = os.environ.get("DATABASE_URL")
    if not url:
        note("error", "DATABASE_URL is not set (add it as a GitHub secret)")
        return 1
    api = Api(*credentials())
    conn = db.connect(url)
    db.ensure_schema(conn)
    finished = db.done_days(conn)
    recent = {end - timedelta(days=i) for i in range(redo_recent)}
    todo = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    todo = [d for d in todo if d not in finished or d in recent]
    print(f"{len(todo)} days to fetch between {start} and {end} ({len(finished)} already done)",
          flush=True)
    total_races = failed = 0
    for d in reversed(todo):          # newest first, so the most useful data lands first
        try:
            races = api.results_for_day(d)
            db.save_day(conn, d, races)
            total_races += len(races)
            print(f"{d}: {len(races)} races saved ({api.count} API calls so far)", flush=True)
        except PlanError as e:
            note("notice", f"Past results refused ({e}); assuming the Basic plan, "
                           "using today's results instead.")
            return run_today(api, conn)
        except Exception as e:  # noqa: BLE001 - record and carry on with the next day
            conn.rollback()
            db.mark_failed(conn, d, f"{type(e).__name__}: {e}")
            failed += 1
            note("warning", f"{d}: FAILED ({type(e).__name__}: {e}); will retry next run")
    note("notice", f"Run finished: {len(todo) - failed} days, {total_races} races, {failed} failed days, "
          f"{api.count} API calls.")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--evening", action="store_true",
                    help="save today's results every 30 min until 23:50 UK time")
    ap.add_argument("--max-hours", type=float, default=5.7)
    ap.add_argument("--start", type=date.fromisoformat, default=None,
                    help="first day (default: 12 months ago, the plan's limit)")
    ap.add_argument("--end", type=date.fromisoformat, default=None,
                    help="last day (default: yesterday, UK time)")
    ap.add_argument("--redo-recent", type=int, default=2,
                    help="re-fetch the last N days even if done, for late corrections")
    a = ap.parse_args()
    if a.test:
        try:
            sys.exit(run_test())
        except Exception as e:  # noqa: BLE001 - show the reason as an annotation
            note("error", f"Test failed: {type(e).__name__}: {e}")
            sys.exit(1)
    if a.evening:
        sys.exit(run_evening(a.max_hours))
    end = a.end or uk_yesterday()
    start = a.start or (datetime.now(ZoneInfo("Europe/London")).date() - timedelta(days=DAYS_BACK))
    sys.exit(run(start, end, a.redo_recent))


if __name__ == "__main__":
    main()
