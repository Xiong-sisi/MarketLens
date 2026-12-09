import json
import urllib.request
import urllib.parse
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor

cache = {}
def report(name, filters, sort, count=100):
    params = urllib.parse.urlencode(dict(reportName=name, columns='ALL', filter=filters, pageSize=count, pageNumber=1, sortColumns=sort, sortTypes=-1))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('https://datacenter-web.eastmoney.com/api/data/v1/get?' + params, timeout=12) as response:
        data = json.load(response)
    if not data.get('success'):
        raise RuntimeError(data.get('message', '龙虎榜查询失败'))
    return (data.get('result') or {}).get('data') or []

def one(code):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    key = (code, now.date().isoformat())
    if key in cache and time.monotonic()-cache[key][0]<300:
        return cache[key][1]
    start = (now.date()-timedelta(days=29)).isoformat()
    filters = f'(SECURITY_CODE="{code}")(TRADE_DATE>=\'{start}\')(TRADE_DATE<=\'{now.date().isoformat()}\')'
    rows = report('RPT_BILLBOARD_DAILYDETAILS', filters, 'TRADE_DATE')
    if not rows:
        value = None
    else:
        date = rows[0]['TRADE_DATE'][:10]
        events = [r for r in rows if r['TRADE_DATE'][:10]==date]
        groups = []
        for event in events:
            f = f'(SECURITY_CODE="{code}")(TRADE_DATE=\'{date}\')(TRADE_ID="{event["TRADE_ID"]}")'
            sides = {}
            for side, suffix, sort in [('buy','BUY','BUY'),('sell','SELL','SELL')]:
                seats = report('RPT_BILLBOARD_DAILYDETAILS'+suffix, f, sort, 5)
                sides[side] = [dict(name=r['OPERATEDEPT_NAME'], buy=r.get('BUY') or 0, sell=r.get('SELL') or 0, net=r.get('NET') or 0) for r in seats]
            groups.append(dict(reason=event['EXPLANATION'], **sides))
        value = dict(date=date, groups=groups)
    cache[key] = (time.monotonic(), value)
    return value

def get_board(codes):
    result, errors = {}, {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {c:pool.submit(one,c) for c in codes}
        for c,job in jobs.items():
            try: result[c]=job.result()
            except Exception as exc: errors[c]=str(exc)
    return dict(items=result, errors=errors, source='东方财富龙虎榜', days=30)
