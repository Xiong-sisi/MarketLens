"""Industry-level turnover and percent change from the public 10jqka board."""
import re
import time
import urllib.request
from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

SOURCE = 'https://q.10jqka.com.cn/thshy/'
_cache = None
_lock = Lock()


def read_page(page):
    url = SOURCE + f'index/field/199112/order/desc/page/{page}/'
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': SOURCE})
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = response.read()
    soup = BeautifulSoup(payload.decode('gb18030', errors='replace'), 'html.parser')
    pagination = soup.select_one('.page_info')
    match = re.fullmatch(r'(\d+)\s*/\s*(\d+)', pagination.get_text(strip=True)) if pagination else None
    if not match or int(match[1]) != page:
        raise ValueError('同花顺行业分页未返回')

    rows = []
    for row in soup.select('table tbody tr'):
        cells = [cell.get_text(strip=True) for cell in row.find_all('td', recursive=False)]
        if not cells or not cells[0].isdigit():
            continue
        if len(cells) < 5:
            raise ValueError('同花顺行业数据不完整')
        rank, name, change, _, amount = cells[:5]
        rows.append((int(rank), {
            'name': name,
            'change': number(change),
            'amount': number(amount),
        }))
    if not rows:
        raise ValueError('同花顺未返回行业数据')
    return int(match[2]), rows


def number(value):
    if value in ('', '-', '--', '—'):
        return None
    return float(value.replace(',', '').rstrip('%'))


def get_industries():
    global _cache
    with _lock:
        now = time.monotonic()
        if _cache and now - _cache[0] < 270:
            return _cache[1]
        try:
            pages, rows = read_page(1)
            if not 1 <= pages <= 20:
                raise ValueError('同花顺行业页数异常')
            for page in range(2, pages + 1):
                total, more = read_page(page)
                if total != pages:
                    raise ValueError('同花顺行业分页发生变化')
                rows.extend(more)
            items = [item for _, item in rows]
            if ([rank for rank, _ in rows] != list(range(1, len(rows) + 1))
                    or len({item['name'] for item in items}) != len(items)):
                raise ValueError('同花顺行业分页存在重复或缺项')
            value = dict(items=items, updated_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat())
        except (OSError, ValueError):
            value = dict(_cache[1] if _cache else {'items': []})
            value['error'] = '同花顺行业榜暂未更新'
        _cache = (now, value)
        return value
