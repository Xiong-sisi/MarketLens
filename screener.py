import json
import re
from concurrent.futures import ThreadPoolExecutor
import time
import urllib.request
import urllib.parse
from datetime import datetime
from threading import Lock, Thread
from zoneinfo import ZoneInfo

_cache = None
_lock = Lock()
_metrics = {}
_metrics_busy = set()
_prior_pools = {}

def continuous(rows, now):
    minute = now.hour * 60 + now.minute
    return any(r[0] == now.date().isoformat() for r in rows) and (570 <= minute < 690 or 780 <= minute < 897)

def enrich_background(value, date):
    try:
        from elements import enrich
        items = [dict(item) for item in value["items"]]
        enrich(items, date)
        value["items"] = items
    except Exception:
        pass

def failed_boards(prior, broken):
    return [
        dict(code=row['c'], name=row['n'], boards=int(prior[row['c']]['lbc']),
             breaks=row.get('zbc'), change=row.get('zdp'),
             price=row['p'] / 1000 if isinstance(row.get('p'), (int, float)) else None,
             industry=row.get('hybk'), broken=True)
        for row in broken if row['c'] in prior
    ]


def quote_limit_down_codes(date):
    """Cross-check the market's largest decliners against quoted limit prices."""
    endpoint = 'https://push2.eastmoney.com/api/qt/clist/get?'
    symbols = []
    page = 1
    rows_read = 0
    while True:
        params = urllib.parse.urlencode(dict(
            pn=page, pz=100, po=0, np=1, fltt=2, fid='f3',
            fs='m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048',
            fields='f12,f13,f3',
        ))
        data = read(endpoint + params)['data']
        rows = data['diff']
        if not rows:
            raise ValueError('全市场行情未返回股票')
        reached_cutoff = False
        for row in rows:
            change = row.get('f3')
            if not isinstance(change, (float, int)):
                continue
            if change > -3:
                reached_cutoff = True
                break
            code = row['f12']
            market = 'sh' if row['f13'] == 1 else 'bj' if code.startswith(('4', '8', '9')) else 'sz'
            symbols.append(market + code)
        rows_read += len(rows)
        if reached_cutoff or rows_read >= data['total']:
            break
        page += 1

    stamp = date.replace('-', '')
    def check(batch):
        request = urllib.request.Request('https://qt.gtimg.cn/q=' + ','.join(batch),
                                         headers={'User-Agent': 'Mozilla/5.0'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=8) as response:
            raw = response.read().decode('gb18030')
        checked = set()
        found = set()
        for symbol, payload in re.findall(r'v_((?:sh|sz|bj)\d{6})="([^"]*)"', raw):
            fields = payload.split('~')
            if len(fields) <= 48 or not fields[30].startswith(stamp):
                continue
            try:
                price, floor = float(fields[3]), float(fields[48])
            except ValueError:
                continue
            checked.add(symbol)
            if floor > 0 and price == floor:
                found.add(symbol[2:])
        return checked, found

    checked, found = set(), set()
    batches = [symbols[i:i + 80] for i in range(0, len(symbols), 80)]
    with ThreadPoolExecutor(max_workers=4) as executor:
        for verified, matches in executor.map(check, batches):
            checked.update(verified)
            found.update(matches)
    if symbols and not checked:
        raise ValueError('补查行情日期不符')
    return found, len(checked) < len(set(symbols))


def load_metrics(value, days, date):
    metrics = dict(_metrics.get(date, {}))
    def pool(topic, target, sort='fbt:asc'):
        params = urllib.parse.urlencode(dict(ut='7eea3edcaed734bea9cbfc24409ed989', dpt='wz.ztzt', Pageindex=0, pagesize=1000, sort=sort, date=target.replace('-', '')))
        data = read('https://push2ex.eastmoney.com/' + topic + '?' + params).get('data')
        if not data or int(data.get('qdate', 0)) != int(target.replace('-', '')):
            raise ValueError('指标日期不符')
        rows = data.get('pool') or []
        if len(rows) != data.get('tc'):
            raise ValueError('指标数据不完整')
        return rows
    pool_codes = None
    try:
        pool_codes = {row['c'] for row in pool('getTopicDTPool', date, sort='fund:asc')}
    except Exception:
        pass
    extra_codes = set()
    incomplete = False
    if date == datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat():
        try:
            extra_codes, incomplete = quote_limit_down_codes(date)
        except Exception:
            incomplete = True
    if pool_codes is not None or extra_codes:
        count = len((pool_codes or set()) | extra_codes)
        metrics['limit_down_count'] = count if count or not incomplete else None
        metrics['limit_down_error'] = '部分行情暂未核验，跌停家数可能偏低' if incomplete or pool_codes is None else None
    else:
        metrics['limit_down_error'] = '跌停股池暂未更新'
    prior = None
    try:
        previous = max(r[0] for r in days if r[0] < date)
        if previous not in _prior_pools:
            try:
                prior_rows = pool('getTopicZTPool', previous)
            except (ValueError, OSError):
                # This endpoint is dated by the session after the prior pool.
                prior_rows = [dict(row, lbc=row.get('ylbc'))
                              for row in pool('getYesterdayZTPool', date, sort='zs:desc')]
            if any(int(row.get('lbc') or 0) < 1 for row in prior_rows):
                raise ValueError('前一交易日连板数不完整')
            _prior_pools[previous] = {row['c']: row for row in prior_rows}
        prior = _prior_pools[previous]
        metrics['previous_items'] = [
            dict(code=row['c'], name=row['n'], boards=int(row['lbc']), industry=row.get('hybk'))
            for row in prior.values()
        ]
        promoted = sum(r['code'] in prior and r['boards'] >= 2 for r in value['items'])
        metrics['promoted_count'] = promoted
        metrics['previous_limit_up_count'] = len(prior)
        metrics['promotion_rate'] = round(promoted / len(prior) * 100, 1) if prior else None
        metrics['promotion_error'] = None
    except Exception as exc:
        metrics['promotion_error'] = str(exc)
    try:
        if prior is None:
            raise ValueError('前一交易日榜单不可用')
        metrics['broken_items'] = failed_boards(prior, pool('getTopicZBPool', date, sort='zdp:desc')) if prior else []
        metrics['broken_error'] = None
    except Exception:
        metrics['broken_error'] = '炸板数据暂未更新'
    metrics['_at'] = time.monotonic()
    _metrics[date] = metrics
    value.update(metrics)
    _metrics_busy.discard(date)

def read(url):
    request = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=12) as response:
        return json.load(response)

def completed_date(rows, now):
    today = now.date().isoformat()
    eligible = [r[0] for r in rows if r[0] < today or (r[0] == today and now.hour >= 15)]
    if not eligible:
        raise RuntimeError("无法确认最近完整交易日")
    return max(eligible)

def cached_ladder_codes():
    snapshot = _cache
    if snapshot is None:
        return []
    value = snapshot[2]
    metrics = _metrics.get(value['date'], {})
    return list(dict.fromkeys(
        row['code'] for rows in (value['items'], metrics.get('previous_items', []),
                                 metrics.get('broken_items', []))
        for row in rows
    ))


def get_pool():
    with _lock:
        return _get_pool()

def _get_pool():
    global _cache
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    today = now.date().isoformat()
    minute = now.hour * 60 + now.minute
    cache_key = (today, 'am' if 570 <= minute < 690 else 'pm' if 780 <= minute < 897 else 'closed', now.hour >= 15)
    if _cache and _cache[0]==cache_key and time.monotonic()-_cache[1]<(5 if _cache[2].get("live") else 60):
        _cache[2].update(_metrics.get(_cache[2]['date'], {}))
        return _cache[2]
    daily = read('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000001,day,,,20,qfq')
    index = daily['data']['sh000001']
    days = index.get('day') or index.get('qfqday') or []
    live = continuous(days, now)
    date = today if live else completed_date(days, now)
    params = urllib.parse.urlencode(dict(ut='7eea3edcaed734bea9cbfc24409ed989',dpt='wz.ztzt',Pageindex=0,pagesize=1000,sort='fbt:asc',date=date.replace('-','')))
    result = read('https://push2ex.eastmoney.com/getTopicZTPool?'+params)
    data = result.get('data')
    if not data or int(data.get('qdate',0))!=int(date.replace('-','')):
        raise RuntimeError('数据源返回日期与最近完整交易日不一致，请稍后刷新')
    rows = data.get('pool') or []
    if len(rows)!=data.get('tc'):
        raise RuntimeError('涨停股池数据不完整')
    rows.sort(key=lambda r: int(r.get('lbc') or 0), reverse=True)
    value = dict(live=live, updated_at=now.isoformat(), date=date, source='东方财富涨停股池', total=len(rows), items=[dict(code=r['c'],name=r['n'],price=r['p']/1000,change=r['zdp'],boards=r['lbc'],first=str(r['fbt']).zfill(6),last=str(r['lbt']).zfill(6),breaks=r['zbc'],industry=r['hybk'],amount=r['amount'],fund=r['fund'],turnover=r['hs']) for r in rows])
    value.update(_metrics.get(date, {}))
    if date not in _metrics_busy and time.monotonic() - _metrics.get(date, {}).get('_at', -60) >= 15:
        _metrics_busy.add(date)
        Thread(target=load_metrics, args=(value, days, date), daemon=True).start()
    Thread(target=enrich_background, args=(value, date), daemon=True).start()
    _cache = (cache_key,time.monotonic(),value)
    return value
