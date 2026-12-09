"""Run one incremental refresh, or keep each selected source on its own cadence."""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path

from collect_sources import collect
from documents import DEFAULT_DB, collect_cninfo, open_db
from source_status import CST, DEFAULT_CODES, INTERVAL_SECONDS, incremental_start


AVAILABLE_SOURCES = (*INTERVAL_SECONDS, "cls_headlines")


def refresh(db_path, source, code, initial_days):
    end = datetime.now(CST).date()
    with closing(open_db(db_path)) as db:
        start = incremental_start(db, source, code, end, initial_days)
        if source == "cninfo":
            result = collect_cninfo(db, code, start, end, mode="incremental")
        else:
            result = collect(db, source, start.isoformat(), end.isoformat(), mode="incremental")
    return dict(source=source, stock_code=code or None, start=start.isoformat(),
                end=end.isoformat(), **result)


def run(db_path, jobs, initial_days, loop):
    with closing(open_db(db_path)):
        pass
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        due = dict.fromkeys(jobs, 0)
        active = {}
        had_error = False
        try:
            while due or active:
                for job, deadline in list(due.items()):
                    if deadline > time.monotonic():
                        continue
                    source, code = job
                    if source == "cninfo" and any(key[0] == source for key in active):
                        continue
                    active[job] = pool.submit(refresh, db_path, source, code, initial_days)
                    del due[job]
                for job, future in list(active.items()):
                    if not future.done():
                        continue
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = dict(source=job[0], stock_code=job[1] or None, errors=[dict(error=str(exc))])
                    failed = bool(result["errors"])
                    had_error |= failed
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                    del active[job]
                    if loop:
                        delay = INTERVAL_SECONDS[job[0]] * (2 if failed else 1)
                        due[job] = time.monotonic() + delay
                if due or active:
                    time.sleep(1)
        except KeyboardInterrupt:
            for future in active.values():
                future.cancel()
            return 130
        return int(had_error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="*", help=", ".join(AVAILABLE_SOURCES))
    parser.add_argument("--stock-code", action="append", default=None, help="Repeat for each CNINFO watch code")
    parser.add_argument("--initial-days", type=int, default=7)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    sources = list(dict.fromkeys(args.sources or INTERVAL_SECONDS))
    codes = list(dict.fromkeys(args.stock_code or DEFAULT_CODES))
    if set(sources) - set(AVAILABLE_SOURCES):
        parser.error("Select from " + ", ".join(AVAILABLE_SOURCES))
    if args.loop and "cls_headlines" in sources:
        parser.error("cls_headlines is on demand; run it without --loop")
    if args.initial_days < 1 or any(not re.fullmatch(r"[0-9]{6}", code) for code in codes):
        parser.error("Use positive --initial-days and six-digit --stock-code values")
    jobs = [(source, code) for source in sources
            for code in (codes if source == "cninfo" else [""])]
    return run(args.db, jobs, args.initial_days, args.loop)


if __name__ == "__main__":
    raise SystemExit(main())
