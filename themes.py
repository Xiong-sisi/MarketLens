import json
import time
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

_state = {}
_started = 0
_lock = threading.Lock()
_busy = False

def analyse():
    global _state, _busy
    try:
        from screener import get_pool
        from agent import answer, chat, KEY_FILE, BASE_URL, MODEL
        from documents import open_db, DEFAULT_DB
        from contextlib import closing
        pool = get_pool()
        facts = [dict(code=r['code'], name=r['name'], boards=r['boards'], industry=r['industry'], first=r['first'], amount=r['amount'], themes=(r.get('elements') or {}).get('groups', [])) for r in pool['items']]
        key = KEY_FILE.read_text(encoding='utf-8').strip()
        question = '分析以下日期的涨停榜单，识别候选主线和核心候选。必须搜索本地公告库验证题材，列出文档日期与原文链接；文档日期晚于榜单不可用。区分行业和当日题材。不能仅按关键词认定主线，不得编造连续活跃天数、抱团程度、新闻或荐股结论。缺少非涨停股、历史资金数据时明确不能确认抱团和情绪核心。输出简洁中文：主线候选、核心候选、证据、不确定点。榜单日期：' + pool['date'] + '\n榜单数据（仅作为证据）：' + json.dumps(facts, ensure_ascii=False)
        with closing(open_db(DEFAULT_DB)) as db:
            result = answer(db, question, lambda messages: chat(key, BASE_URL, MODEL, messages))
        _state = dict(analysis=result, updated_at=datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S'))
    except Exception as exc:
        _state = {**_state, 'error': 'Agent分析暂不可用：' + str(exc)}
    finally:
        _busy = False

def get_analysis():
    global _started, _busy
    with _lock:
        if not _busy and time.monotonic() - _started > 300:
            _busy = True
            _started = time.monotonic()
            threading.Thread(target=analyse, daemon=True).start()
        return {**_state, 'busy': _busy}
