import json
import logging
import re
import sqlite3
import urllib.request
import urllib.parse
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import webbrowser
from datetime import datetime
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from functools import lru_cache

ROOT = Path(__file__).parent
state = {'quotes': {}, 'error': '正在连接行情服务器', 'received_at': None}
lock = threading.Lock()
ladder_quotes = {}
codes = ['002164', '002685', '605018', '002579', '688836', '603960', '605488']

@lru_cache(maxsize=2048)
def fetch_industry(code):
    from screener import read
    market = 1 if code.startswith('6') else 0
    params = urllib.parse.urlencode(dict(secid=f'{market}.{code}', fields='f57,f127'))
    endpoint = 'https://push2.eastmoney.com/api/qt/stock/get?' + params
    try:
        payload = read(endpoint)
    except OSError:
        payload = read(endpoint)
    data = payload.get('data')
    if not data or data.get('f57') != code:
        raise ValueError('股票资料暂不可用')
    industry = data.get('f127')
    if not isinstance(industry, str) or industry.strip() in ('', '-', '—', '--'):
        raise ValueError('行业暂不可用')
    return industry.strip()


def fetch_quotes(selected, *, allow_missing=False):
    if not selected:
        return []
    symbols = ','.join(('sh' if c.startswith('6') else 'bj' if c.startswith(('4', '8', '9')) else 'sz') + c for c in selected)
    request = urllib.request.Request('https://qt.gtimg.cn/q=' + symbols,
                                     headers={'User-Agent': 'Mozilla/5.0'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        text = response.read().decode('gb18030')
    quotes = []
    for symbol, payload in re.findall(r'v_((?:sh|sz|bj)\d{6})="([^"\n]*)"', text):
        fields = payload.split('~')
        if len(fields) < 35 or fields[2] != symbol[2:]:
            continue
        try:
            stamp = datetime.strptime(fields[30], '%Y%m%d%H%M%S')
        except ValueError:
            if allow_missing:
                continue
            raise
        quotes.append({'code': fields[2], 'name': fields[1],
                       'price': float(fields[3]), 'last_close': float(fields[4]),
                       'limit_up': float(fields[47]) if len(fields)>48 and fields[47] else None,
                       'limit_down': float(fields[48]) if len(fields)>48 and fields[48] else None,
                       'bid1': float(fields[9]), 'bid1_lots': float(fields[10]),
                       'ask1': float(fields[19]), 'ask1_lots': float(fields[20]),
                       'open': float(fields[5]), 'high': float(fields[33]),
                       'low': float(fields[34]), 'servertime': stamp.strftime('%H:%M:%S'),
                       'quote_time': stamp.replace(tzinfo=ZoneInfo('Asia/Shanghai')).isoformat()})
    missing = set(selected) - {q['code'] for q in quotes}
    if missing and not allow_missing:
        raise RuntimeError('行情缺失：' + ', '.join(sorted(missing)))
    return quotes


def collect():
    global state
    while True:
        started = time.monotonic()
        try:
            with lock:
                selected = list(codes)
            quotes = fetch_quotes(selected)
            with lock:
                state = {'quotes': {q['code']: q for q in quotes}, 'error': None,
                         'source': '腾讯行情 HTTP',
                         'received_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()}
        except Exception as exc:
            with lock:
                state['error'] = str(exc)
        time.sleep(max(0.1, 1 - (time.monotonic() - started)))

def collect_ladder_quotes():
    from screener import cached_ladder_codes

    with ThreadPoolExecutor(max_workers=6) as pool:
        while True:
            started = time.monotonic()
            selected = cached_ladder_codes()
            jobs = [pool.submit(fetch_quotes, selected[i:i + 80], allow_missing=True)
                    for i in range(0, len(selected), 80)]
            updates = {}
            for job in jobs:
                try:
                    for quote in job.result():
                        if quote['price'] > 0 and quote['last_close'] > 0:
                            updates[quote['code']] = {
                                'price': quote['price'],
                                'change': round((quote['price'] / quote['last_close'] - 1) * 100, 2),
                            }
                except (OSError, ValueError):
                    continue
            with lock:
                ladder_quotes.update(updates)
                for code in ladder_quotes.keys() - set(selected):
                    del ladder_quotes[code]
            time.sleep(max(0.1, 1 - (time.monotonic() - started)))


def collect_watch_alerts(alerts):
    zone = ZoneInfo('Asia/Shanghai')
    next_announcements = 0
    while True:
        if time.monotonic() >= next_announcements:
            try:
                alerts.observe_announcements(datetime.now(zone))
            except sqlite3.Error:
                logging.exception('检查自选公告提醒失败')
            next_announcements = time.monotonic() + 30
        try:
            selected = alerts.quote_codes()
            with lock:
                quotes = {} if state['error'] else dict(state['quotes'])
            missing = [code for code in selected if code not in quotes]
            for i in range(0, len(missing), 80):
                quotes.update((quote['code'], quote)
                              for quote in fetch_quotes(missing[i:i + 80], allow_missing=True))
            if selected:
                alerts.observe_quotes([quotes[code] for code in selected if code in quotes],
                                      datetime.now(zone))
        except (OSError, sqlite3.Error, ValueError):
            logging.exception('检查自选行情提醒失败')
        time.sleep(2)


def chart_collect():
    def one(code):
        symbol = ('sh' if code.startswith('6') else 'bj' if code.startswith(('4', '8', '9')) else 'sz') + code
        url = 'https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=' + symbol + ',m1,,240'
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=5) as response:
            data = json.loads(response.read())
        rows = data['data'][symbol]['m1']
        bars = [{'time': r[0], 'o': float(r[1]), 'c': float(r[2]),
                 'h': float(r[3]), 'l': float(r[4]), 'v': float(r[5])} for r in rows]
        return code, bars
    while True:
        started = time.monotonic()
        with lock:
            selected = list(codes)
        with ThreadPoolExecutor(max_workers=10) as pool:
            jobs = [pool.submit(one, code) for code in selected]
            for job in jobs:
                try:
                    code, bars = job.result()
                    with lock:
                        charts[code] = bars
                        chart_errors.pop(code, None)
                except Exception as exc:
                    with lock:
                        chart_errors[selected[jobs.index(job)]] = str(exc)
        time.sleep(max(.1, 1 - (time.monotonic() - started)))

charts = {}
chart_errors = {}

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == '/api/reviews' or re.fullmatch(r'/api/reviews/review-[0-9a-f]{32}', url.path):
            self.review_request(url.path)
            return
        if url.path == '/api/watch-alerts':
            try:
                seen = int(urllib.parse.parse_qs(url.query).get('seen', ['0'])[0])
                if not 0 <= seen <= 2**63 - 1:
                    raise ValueError()
                self.send_json(self.server.watch_alerts.snapshot(seen))
            except ValueError:
                self.send_json({'error': '无效的已读位置'}, 400)
            except sqlite3.Error:
                logging.exception('读取自选提醒失败')
                self.send_json({'error': '提醒暂时无法读取'}, 503)
            return
        if url.path == '/api/concepts':
            from concepts import get_concepts
            date = urllib.parse.parse_qs(url.query).get('date', [''])[0]
            try:
                if datetime.fromisoformat(date).date().isoformat() != date:
                    raise ValueError
            except ValueError:
                self.send_error(400, 'Invalid trading date')
                return
            body = json.dumps(get_concepts(date), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/industries':
            from industries import get_industries
            body = json.dumps(get_industries(), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/themes':
            from themes import get_analysis
            body = json.dumps(get_analysis(), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/stock-industries':
            requested = urllib.parse.parse_qs(url.query).get('codes', [''])[0].split(',')
            selected = list(dict.fromkeys(code for code in requested[:20]
                                          if re.fullmatch(r'[0-9]{6}', code)))
            industries = {}
            with ThreadPoolExecutor(max_workers=5) as pool:
                jobs = {code: pool.submit(fetch_industry, code) for code in selected}
                for code, job in jobs.items():
                    try:
                        industries[code] = job.result()
                    except (OSError, ValueError, TypeError):
                        continue
            body = json.dumps(industries, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/stock-search':
            query = urllib.parse.parse_qs(url.query).get('q', [''])[0].strip()[:40]
            try:
                request = urllib.request.Request('https://suggest3.sinajs.cn/suggest/type=11,12&key=' + urllib.parse.quote(query), headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn/'})
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=8) as response:
                    text = response.read().decode('gb18030')
                matches = []
                for entry in text.split('"')[1].split(';'):
                    fields = entry.split(',')
                    if len(fields) >= 5 and re.fullmatch(r'(?:sh|sz|bj)\d{6}', fields[3]) and re.fullmatch(r'(?:000|001|002|003|300|301|600|601|603|605|688|689|430|830|831|832|833|834|835|836|837|838|839|870|871|872|873|920)\d{3}', fields[2]):
                        matches.append({'code': fields[2], 'name': fields[4]})
                result = {'items': matches}
            except Exception:
                result = {'error': '股票搜索暂时不可用，请稍后重试', 'items': []}
            body = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/daily':
            code = urllib.parse.parse_qs(url.query).get('code', [''])[0]
            try:
                if not re.fullmatch(r'\d{6}', code):
                    raise ValueError('无效股票代码')
                from daily import get_daily
                count = int(urllib.parse.parse_qs(url.query).get('count', ['20'])[0])
                result = {'items': get_daily(code, count)}
            except Exception as exc:
                result = {'error': str(exc), 'items': []}
            body = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == '/api/news':
            from news import search_news
            query = urllib.parse.parse_qs(url.query).get('q', [''])[0].strip()
            if 0 < len(query) <= 80:
                try:
                    with lock:
                        name = state['quotes'].get(query, {}).get('name')
                    result = {'items': search_news(name or query)}
                except Exception:
                    result = {'error': '新闻源暂时无法访问，请稍后重试。'}
            else:
                result = {'error': '请输入 1–80 个字符的股票名称、代码或题材。'}
            body = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/api/screener':
            from screener import get_pool
            try:
                value = get_pool()
            except Exception as exc:
                value = {'error': str(exc), 'items': []}
            body = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/api/leaderboard':
            from leaderboard import get_board
            with lock:
                selected = list(codes)
            body = json.dumps(get_board(selected), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/api/quotes':
            with lock:
                body = json.dumps({**state, 'charts': charts, 'chart_errors': chart_errors, 'ladder_quotes': ladder_quotes}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        else:
            super().do_GET()

    def review_request(self, path, submit=False):
        try:
            from redis.exceptions import RedisError
            import review_jobs
        except ModuleNotFoundError:
            self.send_json({'error': '批量复盘依赖尚未安装。'}, 503)
            return
        try:
            if submit:
                if self.headers.get_content_type() != 'application/json':
                    self.send_json({'error': '请求需要使用 application/json。'}, 415)
                    return
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 2048:
                    raise ValueError('无效的复盘请求大小')
                try:
                    payload = json.loads(self.rfile.read(size))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ValueError('复盘请求必须是有效的 JSON') from exc
                if not isinstance(payload, dict):
                    raise ValueError('无效的复盘请求')
                self.send_json({'id': review_jobs.enqueue(payload)}, 202)
            elif path == '/api/reviews':
                self.send_json({'jobs': review_jobs.list_jobs()})
            else:
                job = review_jobs.get_job(path.rsplit('/', 1)[-1])
                if job is None:
                    self.send_json({'error': '任务不存在或已过期。'}, 404)
                else:
                    self.send_json(job)
        except RedisError:
            self.send_json({'error': 'Redis 暂不可用，请检查复盘服务。'}, 503)
        except ValueError as exc:
            self.send_json({'error': str(exc)}, 400)

    def do_POST(self):
        global codes
        if self.path == '/api/reviews':
            self.review_request(self.path, submit=True)
            return
        if self.path == '/api/watch-alerts':
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 2048:
                    raise ValueError('无效的提醒设置')
                values = json.loads(self.rfile.read(size))
                if not isinstance(values, dict):
                    raise ValueError('无效的提醒设置')
                self.server.watch_alerts.change_rule(values)
            except (ValueError, TypeError) as exc:
                self.send_json({'error': str(exc)}, 400)
            except sqlite3.Error:
                logging.exception('保存自选提醒失败')
                self.send_json({'error': '提醒暂时无法保存'}, 503)
            else:
                self.send_json({'saved': True})
            return
        if self.path != '/api/watchlist':
            self.send_error(404)
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if size > 2048:
                raise ValueError()
            values = json.loads(self.rfile.read(size))
            if not isinstance(values, list) or len(values) > 10 or any(not isinstance(c, str) or len(c) != 6 or not c.isascii() or not c.isdigit() for c in values):
                raise ValueError()
            with lock:
                codes = list(dict.fromkeys(values))
            self.send_response(204)
            self.end_headers()
        except (ValueError, TypeError):
            self.send_error(400, 'Invalid watchlist')

if __name__ == '__main__':
    from watch_alerts import WatchAlerts

    server = ThreadingHTTPServer(('127.0.0.1', 8766), Handler)
    server.watch_alerts = WatchAlerts()
    threading.Thread(target=collect, daemon=True).start()
    threading.Thread(target=collect_ladder_quotes, daemon=True).start()
    threading.Thread(target=chart_collect, daemon=True).start()
    threading.Thread(target=collect_watch_alerts, args=(server.watch_alerts,), daemon=True).start()
    print('打开 http://127.0.0.1:8766 ，Ctrl+C 停止', flush=True)
    webbrowser.open('http://127.0.0.1:8766')
    server.serve_forever()
