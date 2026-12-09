import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

def search_news(query):
    params = urllib.parse.urlencode({
        "q": query + " (股票 OR 公告 OR 财经) when:7d",
        "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans",
    })
    request = urllib.request.Request(
        "https://news.google.com/rss/search?" + params,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        feed = ET.fromstring(response.read(2_000_000))
    items, seen = [], set()
    for entry in feed.findall("./channel/item"):
        title = entry.findtext("title", "").strip()
        source = entry.findtext("source", "")
        headline = title.removesuffix(" - " + source) if source else title
        key = re.sub(r"[^\w]", "", headline).casefold()
        link = entry.findtext("link", "")
        if not key or key in seen or not link.startswith("https://news.google.com/"):
            continue
        seen.add(key)
        try:
            published = parsedate_to_datetime(entry.findtext("pubDate", "")).isoformat()
        except (ValueError, TypeError):
            published = None
        items.append(dict(title=headline, source=source, link=link, published=published))
    items.sort(key=lambda item: item["published"] or "", reverse=True)
    return items[:30]
