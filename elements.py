import json
import urllib.request
import urllib.parse
import urllib.error
import time
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor

CACHE = Path(__file__).with_name('elements-cache.json')

def fetch(code, date):
    request = urllib.request.Request(f'https://www.dabanke.com/gupiao-{code}.html', headers={'User-Agent':'Mozilla/5.0'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=12) as response:
        soup = BeautifulSoup(response.read().decode('utf-8'), 'html.parser')
    hero = soup.select_one('.stock-detail-hero')
    province = None
    if hero:
        for dt in hero.select('dt'):
            if dt.get_text(strip=True)=='地区':
                province = dt.find_next_sibling('dd').get_text(strip=True)
    if not province or province=='—':
        raise RuntimeError('省份字段缺失')
    groups = []
    for group in soup.select('.stock-theme-group'):
        summary = group.select_one('summary strong')
        tags = list(dict.fromkeys(n.get_text(strip=True) for n in group.select('tbody td strong') if n.get_text(strip=True) not in ('','—')))
        if tags:
            groups.append(dict(name=summary.get_text(strip=True) if summary else '其他标签', tags=tags))
    reasons = []
    for row in soup.select('tr'):
        cells = row.find_all('td', recursive=False)
        if len(cells)>=4 and cells[0].get_text(strip=True)==date:
            strong = cells[-1].find('strong')
            if strong:
                reasons.extend(strong.get_text(strip=True).split('+'))
    if reasons:
        groups.insert(0,dict(name='当日涨停题材', tags=list(dict.fromkeys(reasons))))
    if not groups:
        raise RuntimeError('题材字段缺失')
    return dict(province=province,groups=groups,source='打板客',url=f'https://www.dabanke.com/gupiao-{code}.html',date=date)

def enrich(items,date):
    try:
        cache=json.loads(CACHE.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        cache={}
    keydate=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    # Bulk basic profiles avoid repeated per-stock requests.
    params=urllib.parse.urlencode(dict(reportName='RPT_F10_BASIC_ORGINFO',columns='SECURITY_CODE,PROVINCE',pageSize=10000))
    provinces={}
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('https://datacenter.eastmoney.com/securities/api/data/v1/get?'+params,timeout=12) as response:
            basic=json.load(response)
        provinces={r['SECURITY_CODE']:r['PROVINCE'] for r in (basic.get('result') or {}).get('data',[])}
    except Exception:
        pass
    def profile(item):
        code=item['code']
        if code in provinces:
            return
        key='province:'+code
        if key in cache:
            provinces[code]=cache[key]
            return
        try:
            query=urllib.parse.urlencode(dict(reportName='RPT_F10_BASIC_ORGINFO',columns='ALL',filter=f'(SECURITY_CODE="{code}")',pageSize=1))
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open('https://datacenter.eastmoney.com/securities/api/data/v1/get?'+query,timeout=12) as response:
                basic=json.load(response)
            province=basic['result']['data'][0]['PROVINCE']
            if province:
                provinces[code]=province
                cache[key]=province
        except Exception:
            pass
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(profile,items))
    cooldown=cache.get('_cooldown_until',0)>time.time()
    for item in items:
        key=keydate+':'+date+':'+item['code']
        value=cache.get(key)
        if not value and not cooldown:
            try:
                value=fetch(item['code'],date)
                cache[key]=value
            except urllib.error.HTTPError as exc:
                if exc.code==429:
                    cooldown=True
                    cache['_cooldown_until']=time.time()+3600
            except Exception:
                pass
        if value:
            item['elements']=value
        else:
            item['elements']=dict(province=provinces.get(item['code']) or '待核实',groups=[dict(name='行业（东方财富）',tags=[item['industry']])],source='东方财富公司资料；打板客题材暂缺',url=f'https://www.dabanke.com/gupiao-{item["code"]}.html',date=date,incomplete=True)
            item['elements_error']='打板客限流或资料暂缺，完整题材待补充'
    CACHE.write_text(json.dumps(cache,ensure_ascii=False),encoding='utf-8')
    return items
