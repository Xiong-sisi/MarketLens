import time
from screener import read

_cache = {}

def get_daily(code, count=20):
    count = max(5, min(250, int(count)))
    key = (code, count)
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < 15:
        return cached[1]
    symbol = ('sh' if code.startswith('6') else 'sz') + code
    data = read('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=' + symbol + ',day,,,' + str(count) + ',qfq')['data'][symbol]
    rows = data.get('qfqday') or data.get('day') or []
    if not rows:
        raise RuntimeError('日K线数据暂缺')
    bars = [dict(time=r[0], o=float(r[1]), c=float(r[2]), h=float(r[3]), l=float(r[4])) for r in rows[-count:]]
    _cache[key] = (time.monotonic(), bars)
    return bars
