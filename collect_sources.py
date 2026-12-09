"""Additional sources for the shared document database."""
import argparse
import gzip
import hashlib
import io
import json
import re
import time
from datetime import date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from documents import CST, DEFAULT_DB, ingest_document, open_db
from source_status import record_run

SSE = "https://www.sse.com.cn"
SZSE = "https://www.szse.cn"
BSE = "https://www.bse.cn"
MIIT = "https://www.miit.gov.cn"
POLICY = MIIT + "/search/zcwjk.html?category=183&tpl=14&websiteid=110000000000000"
POLICY_CATEGORIES = ("通知", "通告", "命令（令）", "建议提案复文", "决定", "通报", "公告", "意见", "批复", "函")
FLASH = "https://www.chinanews.com.cn/rss/finance.xml"


def fetch(url, referer=None, form=None, json_body=None, limit=16_000_000):
    headers = {"User-Agent": "Mozilla/5.0", "Referer": referer or url}
    data = urlencode(form).encode() if form else None
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode()
    req = Request(url, data=data, headers=headers)
    with urlopen(req, timeout=15) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Response exceeds size limit")
    if payload.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as compressed:
            payload = compressed.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("Decompressed response exceeds size limit")
    return payload


def decode_json(payload):
    text = payload.decode("utf-8-sig").strip()
    match = re.fullmatch(r"[\w$.]+\((.*)\)\s*;?", text, re.S)
    return json.loads(match[1] if match else text)


def sse(start, end):
    params = urlencode(dict(isPagination="true", productId="", keyWord="",
        securityType="0101", reportType="ALL", beginDate=start, endDate=end,
        **{"pageHelp.pageSize": 25, "pageHelp.pageNo": 1}))
    data = decode_json(fetch("https://query.sse.com.cn/security/stock/queryCompanyBulletin.do?" + params, SSE + "/"))
    for row in data["pageHelp"]["data"] or []:
        yield row["TITLE"], row["SSEDATE"], urljoin("https://static.sse.com.cn", row["URL"]), row.get("SECURITY_CODE")


def szse(start, end):
    params = dict(secCode=[], channelCode=["listedNotice_disc"],
                  pageSize=25, pageNum=1, startDate=start, endDate=end)
    data = decode_json(fetch(SZSE + "/api/disc/announcement/annList?random=0.5",
                             SZSE + "/", json_body=params))
    for row in data["data"] or []:
        code = row.get("secCode")
        if isinstance(code, list):
            code = code[0] if len(code) == 1 else None
        yield row["title"], row["publishTime"], urljoin("https://disc.static.szse.cn", row["attachPath"]), code


def bse(start, end):
    data = decode_json(fetch(BSE + "/disclosureInfoController/infoResult.do", BSE + "/disclosure/announcement.html", {
        "flag": 1, "page": 0, "companyCd": "", "disclosureType": "5",
        "startTime": start, "endTime": end,
    }))
    for row in data[0]["listInfo"]["content"]:
        yield row["disclosureTitle"], row.get("publishDate") or row["disclosureDate"], urljoin(BSE, row["destFilePath"]), row.get("companyCd")


def fetch_policy(url):
    """Retry intermittent transport failures, but respect HTTP errors."""
    for attempt in range(3):
        try:
            return fetch(url, POLICY)
        except HTTPError:
            raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise


def policy(start, end, category=None):
    page_size = 10
    params = dict(websiteid="110000000000000", scope="basic", q="", pg=page_size,
                  cateid=196, pos="title_text,infocontent,titlepy", begin=start, end=end,
                  dateField="deploytime", _cus_eq_typename=category or "",
                  selectFields="title,deploytime,url,typename", group="distinct", level=6,
                  sortFields='[{"name":"deploytime","type":"desc"}]')
    seen_pages = set()
    seen_urls = set()
    page = 1
    while True:
        params["p"] = page
        data = decode_json(fetch_policy(MIIT + "/search-front-server/api/search/info?" + urlencode(params)))
        if not data.get("success"):
            raise ValueError(f"MIIT archive query failed: {data.get('code')}")
        result = data["data"]["searchResult"]
        total = int(result["totalHits"])
        groups = result["dataResults"] or []
        if not groups:
            if (page - 1) * page_size < total:
                raise ValueError(f"MIIT archive returned an empty page unexpectedly: {page}")
            break
        rows = [group["groupData"][0]["data"] for group in groups]
        page_urls = tuple(row["url"] for row in rows)
        if page_urls in seen_pages:
            raise ValueError(f"MIIT archive repeated page {page}")
        seen_pages.add(page_urls)
        for row in rows:
            if category and row.get("typename") != category:
                raise ValueError(f"MIIT archive returned a different category: {row.get('typename')}")
            stamp = datetime.fromtimestamp(int(row["deploytime"]) / 1000, CST).date().isoformat()
            if not start <= stamp <= end:
                continue
            parts = urlsplit(urljoin(MIIT, row["url"]))
            if parts.scheme != "https" or parts.hostname != "www.miit.gov.cn":
                raise ValueError(f"Unexpected MIIT document domain: {parts.hostname}")
            url = MIIT + parts.path
            if url in seen_urls:
                continue
            seen_urls.add(url)
            title = BeautifulSoup(row["title"], "html.parser").get_text(" ", strip=True)
            if not title:
                raise ValueError(f"Missing MIIT document title: {url}")
            yield title, stamp, url, None
        if page * page_size >= total:
            break
        page += 1


def flash(start, end):
    from email.utils import parsedate_to_datetime
    from xml.etree import ElementTree as ET

    feed = ET.fromstring(fetch(FLASH))
    if feed.find("channel") is None:
        raise ValueError("Unexpected RSS format")
    for item in feed.findall("./channel/item"):
        stamp = parsedate_to_datetime(item.findtext("pubDate")).astimezone(CST).date()
        yield item.findtext("title"), stamp.isoformat(), item.findtext("link"), None, item.findtext("description", "")


CNINFO = "https://www.cninfo.com.cn"


def cninfo_market(plate, start, end):
    form = dict(pageNum=1, pageSize=25, tabName="fulltext", column="szse",
                plate=plate, stock="", seDate=f"{start}~{end}", searchkey="", category="")
    data = decode_json(fetch(CNINFO + "/new/hisAnnouncement/query", CNINFO + "/", form))
    for row in data["announcements"] or []:
        attachment = urlsplit(row["adjunctUrl"])
        if attachment.scheme or attachment.netloc or not attachment.path.lower().endswith(".pdf"):
            continue
        code = row["secCode"]
        published = datetime.fromtimestamp(row["announcementTime"] / 1000, CST).date().isoformat()
        params = urlencode(dict(stockCode=code, announcementId=row["announcementId"],
                                orgId=row["orgId"], announcementTime=published))
        detail = CNINFO + "/new/disclosure/detail?" + params
        pdf = "https://static.cninfo.com.cn/" + row["adjunctUrl"].lstrip("/")
        title = BeautifulSoup(row["announcementTitle"], "html.parser").get_text()
        yield title, published, pdf, code, detail


def sse_cninfo(start, end):
    yield from cninfo_market("sh", start, end)


def bse_cninfo(start, end):
    yield from cninfo_market("bj", start, end)


CLS_HEADLINES = "https://api3.cls.cn/share/subject/1505?os=web&sv=879"


def cls_headline_page(cursor):
    query = urlencode(dict(app="cailianpress", LastTime=cursor, PageNum=20, os="web", sv=879))
    sha1 = hashlib.sha1(query.encode()).hexdigest()
    signature = hashlib.md5(sha1.encode()).hexdigest()
    url = "https://i.cls.cn/articles/subject/v1/1505?sign=" + signature + "&" + query
    for attempt in range(3):
        try:
            rows = decode_json(fetch(url, CLS_HEADLINES))
            if not isinstance(rows, list):
                raise ValueError("Unexpected CLS headline archive response")
            return rows
        except HTTPError:
            raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def cls_headlines(start, end):
    start_date = date.fromisoformat(start)
    end_date = date.fromisoformat(end)
    cursor = int(datetime.combine(end_date + timedelta(days=1), datetime.min.time(), CST).timestamp())
    seen = set()
    while True:
        rows = cls_headline_page(cursor)
        if not rows:
            return
        oldest = min(int(row["ArticleTime"]) for row in rows)
        if oldest >= cursor:
            raise ValueError("CLS headline archive cursor did not advance")
        for row in rows:
            if str(row["ArticleType"]) == "-1":
                continue
            article_id = str(row["ArticleId"])
            stamp = datetime.fromtimestamp(int(row["ArticleTime"]), CST)
            if not start_date <= stamp.date() <= end_date or article_id in seen:
                continue
            if not article_id.isdecimal():
                raise ValueError("Invalid CLS headline article ID")
            seen.add(article_id)
            title = BeautifulSoup(row["ArticleTitle"] or "", "html.parser").get_text(" ", strip=True)
            if not title:
                title = f"财联社头条（无原标题，{article_id}）"
            link = f"https://api3.cls.cn/share/article/{article_id}?os=web&sv=879&app="
            yield title, stamp.isoformat(timespec="seconds"), link, None, article_id
        if datetime.fromtimestamp(oldest, CST).date() < start_date:
            return
        cursor = oldest
        time.sleep(0.5)


SOURCES = dict(sse=sse, szse=szse, bse=bse, policy=policy, flash=flash,
               sse_cninfo=sse_cninfo, bse_cninfo=bse_cninfo, cls_headlines=cls_headlines)


def collect(db, source, start, end, policy_category=None, mode="manual"):
    return record_run(db, source, policy_category or "", start, end,
                      lambda: _collect(db, source, start, end, policy_category), mode)


def _collect(db, source, start, end, policy_category):
    result = dict(imported=0, existing=0, errors=[])
    try:
        records = policy(start, end, policy_category) if source == "policy" else SOURCES[source](start, end)
        for record in records:
            title, stamp, url, code, *summary = record
            try:
                published = date.fromisoformat(stamp[:10]).isoformat()
                if not start <= published <= end:
                    continue
                pdf_url = pdf_path = None
                source_id = summary[0] if source == "cls_headlines" else hashlib.sha256(url.encode()).hexdigest()
                if db.execute("SELECT 1 FROM documents WHERE source=? AND source_id=?",
                              (source, source_id)).fetchone():
                    result["existing"] += 1
                    continue
                if source == "policy":
                    page = BeautifulSoup(fetch_policy(url), "html.parser")
                    body_element = page.select_one("#con_con, .art-con, .art-content, .article-content, .TRS_Editor, article")
                    body = body_element.get_text("\n", strip=True) if body_element else ""
                elif source == "cls_headlines":
                    body = title
                elif source == "flash":
                    body = BeautifulSoup(summary[0], "html.parser").get_text(" ", strip=True) or title
                else:
                    import pymupdf
                    pdf_url = url
                    referer = {"sse": SSE, "szse": SZSE, "bse": BSE}.get(source, CNINFO)
                    payload = fetch(url, referer=referer + "/", limit=16 * 1024 * 1024)
                    if not payload.startswith(b"%PDF-"):
                        if source == "sse" and b"var arg1=" in payload[:4096]:
                            result["errors"].append(dict(url=url, error="SSE returned a JavaScript challenge"))
                            break
                        raise ValueError("Attachment is not a PDF")
                    with pymupdf.open(stream=payload, filetype="pdf") as pdf:
                        body = "\n".join(page.get_text(sort=True) for page in pdf).strip()
                if not body:
                    raise ValueError("No extractable text")
                ingest_document(db, dict(source=source, source_id=source_id,
                    stock_code=code, title=title, published=stamp if source == "cls_headlines" else published, url=summary[0] if source.endswith("_cninfo") else url,
                    pdf_url=pdf_url, pdf_path=pdf_path, body=body))
                result["imported"] += 1
            except Exception as exc:
                result["errors"].append(dict(url=url, error=str(exc)))
                if isinstance(exc, TimeoutError) or getattr(exc, "code", None) in (403, 429):
                    break
    except Exception as exc:
        result["errors"].append(dict(error=str(exc)))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="*")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--start", type=date.fromisoformat, help="Inclusive start; overrides --days")
    parser.add_argument("--policy-category", choices=POLICY_CATEGORIES,
                        help="Limit MIIT policy documents to one official archive category")
    parser.add_argument("--db", type=type(DEFAULT_DB), default=DEFAULT_DB)
    args = parser.parse_args()
    sources = args.sources or list(SOURCES)
    if args.days < 1 or set(sources) - SOURCES.keys():
        parser.error("Choose from " + ", ".join(SOURCES) + " and use a positive --days")
    end = args.end or datetime.now(CST).date()
    start = args.start or end - timedelta(days=args.days - 1)
    if start > end:
        parser.error("--start must not follow --end")
    if args.policy_category and "policy" not in sources:
        parser.error("--policy-category requires the policy source")
    db = open_db(args.db)
    try:
        result = {source: collect(db, source, start.isoformat(), end.isoformat(),
                                  args.policy_category if source == "policy" else None)
                  for source in sources}
    finally:
        db.close()
    print(json.dumps(result, ensure_ascii=False))
    return int(any(item["errors"] for item in result.values()))


if __name__ == "__main__":
    raise SystemExit(main())
