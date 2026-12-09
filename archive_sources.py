"""Backfill Chinese finance news and policy archives into the local SQLite corpus."""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from collect_sources import decode_json, fetch
from documents import CST, DEFAULT_DB, ingest_document, open_db
from source_status import record_run

NEWS_ARCHIVE = "https://www.chinanews.com.cn/scroll-news/"
NEWS_ARTICLE = re.compile(r"/cj/\d{4}/\d{2}-\d{2}/(\d+)\.shtml")
NEWS_TIME = re.compile(r"\d{1,2}-\d{1,2}\s+(\d{2}:\d{2})")


def read(url, **kwargs):
    for attempt in range(3):
        try:
            return fetch(url, **kwargs)
        except HTTPError as exc:
            if exc.code not in (500, 502, 503, 504) or attempt == 2:
                raise
        except (TimeoutError, URLError):
            if attempt == 2:
                raise
        time.sleep(attempt + 1)


def news_day(day):
    url = NEWS_ARCHIVE + f"{day:%Y/%m%d}/news.shtml"
    try:
        page = BeautifulSoup(read(url), "html.parser")
        links = page.select("div.dd_bt a[href]")
        if not links:
            raise ValueError("No archive listing found")
        entries = {}
        for a in links:
            path = a["href"]
            match = NEWS_ARTICLE.fullmatch(path)
            if not match:
                continue
            article_id = match[1]
            title = a.get_text(" ", strip=True)
            time_cell = a.parent.parent.select_one(".dd_time")
            stamp = NEWS_TIME.search(time_cell.get_text(" ", strip=True)) if time_cell else None
            published = f"{day.isoformat()}T{stamp[1]}:00+08:00" if stamp else day.isoformat()
            if title:
                entries[article_id] = (title, published, urljoin(url, path))
        return day, entries, None
    except Exception as exc:
        return day, {}, dict(url=url, error=str(exc))


def store(db, source, source_id, title, published, url, body):
    ingest_document(db, dict(source=source, source_id=source_id, stock_code=None,
        title=title, published=published, url=url, pdf_url=None, pdf_path=None, body=body))


def news_archive(db, start, end):
    result = dict(imported=0, existing=0, errors=[])
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    known = {r[0] for r in db.execute("SELECT source_id FROM documents WHERE source='chinanews_archive'")}
    rss_ids = {m[1] for r in db.execute("SELECT url FROM documents WHERE source='flash'")
               if (m := NEWS_ARTICLE.search(urlsplit(r[0]).path))}
    with ThreadPoolExecutor(max_workers=5) as pool:
        stopped = False
        for n, (day, entries, error) in enumerate(pool.map(news_day, days), 1):
            if error:
                result["errors"].append(error)
                if "HTTP Error 429" in error["error"] or "HTTP Error 403" in error["error"]:
                    stopped = True
                    break
            for article_id, (title, published, url) in entries.items():
                if article_id in known or article_id in rss_ids:
                    result["existing"] += 1
                    continue
                store(db, "chinanews_archive", article_id, title, published, url, title)
                known.add(article_id)
                result["imported"] += 1
            if n % 30 == 0:
                print(f"chinanews_archive through {day}: {result['imported']} new", flush=True)
        if stopped:
            pool.shutdown(wait=True, cancel_futures=True)
    return result


GOV_HOST = "https://sousuo.www.gov.cn"
GOV_ARCHIVE = GOV_HOST + "/zcwjk/policyDocumentLibrary"


def gov_archive(db, start, end):
    result = dict(imported=0, existing=0, errors=[], outside_range=0, non_html=0)
    known = {r[0] for r in db.execute("SELECT source_id FROM documents WHERE source='gov_policy'")}
    for year in range(start.year, end.year + 1):
        for kind in ("zhengcelibrary_gw", "zhengcelibrary_bm"):
            page = 1
            seen = set()
            while True:
                params = dict(t=kind, q="", pubtimeyear=year, sort="pubtime", sortType=1,
                              searchfield="title:content:summary", p=page, n=50)
                url = GOV_HOST + "/search-gov/data?" + urlencode(params)
                try:
                    payload = decode_json(read(url, referer=GOV_ARCHIVE))
                    if str(payload.get("code")) != "200":
                        raise ValueError(f"Government archive error: {payload.get('code')}")
                    listing = payload["searchVO"]
                    rows = listing["listVO"] or []
                    pages = int(listing["totalpage"])
                    if not rows and page <= pages:
                        raise ValueError(f"Unexpected empty page {page} of {pages}")
                    ids = {str(row["id"]) for row in rows}
                    if rows and ids <= seen:
                        raise ValueError(f"Repeated page {page}")
                    seen.update(ids)
                except Exception as exc:
                    result["errors"].append(dict(url=url, error=str(exc)))
                    break
                for row in rows:
                    article_id = str(row["id"])
                    try:
                        published = date.fromisoformat(row["pubtimeStr"].replace(".", "-"))
                        if not start <= published <= end:
                            result["outside_range"] += 1
                            continue
                        link = urlsplit(row["url"])
                        if link.scheme not in ("http", "https") or not link.hostname or not link.path.lower().endswith((".htm", ".html", ".shtml")):
                            result["non_html"] += 1
                            continue
                        if article_id in known:
                            result["existing"] += 1
                            continue
                        title = BeautifulSoup(row["title"], "html.parser").get_text(" ", strip=True)
                        excerpt = BeautifulSoup(row.get("summary") or "", "html.parser").get_text(" ", strip=True)
                        issuer = row.get("puborg")
                        if issuer:
                            excerpt = f"发布机构：{issuer}。{excerpt or title}"
                        store(db, "gov_policy", article_id, title, published.isoformat(),
                              row["url"], excerpt or title)
                        known.add(article_id)
                        result["imported"] += 1
                    except (KeyError, ValueError, TypeError) as exc:
                        result["errors"].append(dict(id=article_id, error=str(exc)))
                if page >= pages:
                    print(f"gov_policy {year} {kind}: {len(seen)} records checked", flush=True)
                    break
                page += 1
                time.sleep(0.35)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=ARCHIVES)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(CST).date())
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start cannot follow --end")
    with closing(open_db(args.db)) as db:
        result = record_run(db, args.source, "", args.start.isoformat(), args.end.isoformat(),
                            lambda: ARCHIVES[args.source](db, args.start, args.end))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return int(bool(result["errors"]))


ARCHIVES = {"chinanews_archive": news_archive, "gov_policy": gov_archive}

if __name__ == "__main__":
    raise SystemExit(main())
