"""Build a 10jqka concept ranking from its limit-up pool and F10 memberships."""
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from threading import Lock, Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

SOURCE = 'https://q.10jqka.com.cn/gn/'
_lock = Lock()
_state = {}
_started = {}
_running = set()


def read(url):
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(request, timeout=8) as response:
        return response.read()


def limit_up_codes(date):
    endpoint = 'https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?'
    codes = set()
    for page in range(1, 21):
        params = urlencode(dict(date=date.replace('-', ''), page=page, limit=200, field='code,name'))
        result = json.loads(read(endpoint + params))
        if result.get('status_code') != 0:
            raise ValueError('同花顺涨停名单不可用')
        data = result['data']
        codes.update(row['code'] for row in data['info'])
        if page >= int(data['page']['count']):
            if len(codes) != int(data['page']['total']):
                raise ValueError('同花顺涨停名单不完整')
            return codes
    raise ValueError('同花顺涨停名单页数异常')


@lru_cache(maxsize=6000)
def memberships(code, date):
    soup = BeautifulSoup(read(f'https://basic.10jqka.com.cn/{code}/concept.html'), 'html.parser')
    tags = {}
    for tag in soup.select('a.J_popLink[cid][tag]'):
        cid, name = tag['cid'], tag['tag'].strip()
        if cid.isdigit() and name:
            tags[cid] = name
    if not tags and not soup.find(string=re.compile('概念题材')):
        raise ValueError('同花顺个股概念不可用')
    return tags


def turnover(cid):
    soup = BeautifulSoup(read(SOURCE + f'detail/code/{cid}/'), 'html.parser')
    label = soup.find('dt', string=re.compile(r'^\s*成交额[（(]亿[）)]\s*$'))
    amount = label.find_next_sibling('dd') if label else None
    if amount:
        return float(amount.get_text(strip=True).replace(',', ''))
    return None


def build_rank(date):
    codes = limit_up_codes(date)
    names, counts = {}, Counter()
    failures = 0
    with ThreadPoolExecutor(max_workers=8) as executor:
        jobs = [executor.submit(memberships, code, date) for code in sorted(codes)]
        for job in jobs:
            try:
                tags = job.result()
            except (OSError, ValueError):
                failures += 1
                continue
            names.update(tags)
            counts.update(tags.keys())
        top_counts = counts.most_common(10)
        cutoff = top_counts[-1][1] if top_counts else 1
        candidates = {cid: executor.submit(turnover, cid) for cid, count in counts.items() if count >= cutoff}
        items = []
        for cid, job in candidates.items():
            try:
                amount = job.result()
            except (OSError, ValueError):
                amount = None
            items.append(dict(name=names[cid], code=cid, count=counts[cid], amount=amount))
    items.sort(key=lambda row: (-row['count'], -(row['amount'] or 0), row['name']))
    result = dict(date=date, items=items[:10])
    if failures:
        result['error'] = f'{failures} 只涨停股的概念暂未取到，排名可能不完整'
    return result


def refresh(date):
    try:
        result = build_rank(date)
    except (OSError, ValueError, KeyError, TypeError):
        with _lock:
            result = dict(_state.get(date, {'date': date, 'items': []}))
        result['error'] = '同花顺概念榜暂未更新'
    with _lock:
        _state[date] = result
        _running.discard(date)


def get_concepts(date):
    with _lock:
        now = time.monotonic()
        if date not in _running and (date not in _started or now - _started[date] >= 300):
            _running.add(date)
            _started[date] = now
            Thread(target=refresh, args=(date,), daemon=True).start()
        return dict(_state.get(date, {'date': date, 'items': []}), busy=date in _running)
