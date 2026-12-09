"""Versioned editorial importance rules based on locally available evidence."""
import json
import re

RULE_VERSION = "finance-v2"

POLICY_SOURCES = frozenset(("policy", "gov_policy"))
AUTHORITY = re.compile(r"国务院|证监会|人民银行|央行|金融监管总局|(?:国家)?发改委|财政部|商务部|工信部")
OFFICIAL_DECISION = re.compile(r"国务院令|国务院常务会议|国常会")
POLICY_ACTION = re.compile(r"印发|发布|公布|施行|实施|修订|修改|废止|征求意见|反倾销税")
POLICY_FORM = re.compile(r"条例|办法|规定|实施方案|行动计划|管理措施|规划|政策")
MARKET_EVENT = re.compile(r"终止上市|严重异常波动|同意注册批复|融资保证金|重大资产重组|立案调查|交易规则")
ECONOMIC_EVENT = re.compile(r"降准|降息|公开市场操作|采购经理指数|(?i:PMI)|居民消费价格指数|社会融资规模|(?i:GDP)")
INDUSTRY = re.compile(r"算力|集成电路|半导体|人工智能|新能源|创新药|工业软件|产业链")
COMMENTARY = re.compile(r"时评|评论员|专家解读|如何理解|盘点|信息汇总|要闻汇总|券商策略")


def ensure_scores(db):
    db.execute("""CREATE TABLE IF NOT EXISTS document_scores (
        document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        rule_version TEXT NOT NULL,
        importance_score INTEGER NOT NULL CHECK(importance_score BETWEEN 0 AND 100),
        reasons_json TEXT NOT NULL,
        scored_at TEXT NOT NULL,
        PRIMARY KEY(document_id, rule_version)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS scores_by_version_and_rank
               ON document_scores(rule_version, importance_score DESC)""")


def importance(document):
    title, body = document["title"], document["body"]
    reasons = []

    def add(rule, field, match, points):
        reasons.append(dict(rule=rule, field=field, match=match, points=points))

    official_policy = document["source"] in POLICY_SOURCES
    if official_policy:
        add("official_policy_source", "source", document["source"], 25)
    decision = OFFICIAL_DECISION.search(title)
    authority = AUTHORITY.search(title)
    if decision:
        add("central_decision_in_title", "title", decision[0], 28)
    elif authority:
        add("authority_mentioned_in_title", "title", authority[0], 8)
    action, form = POLICY_ACTION.search(title), POLICY_FORM.search(title)
    if action and form:
        add("concrete_policy_action", "title", f"{action[0]} / {form[0]}", 18)
    elif form:
        add("policy_mention", "title", form[0], 4)
    if official_policy and document["source"] == "gov_policy":
        issuer = re.match(r"发布机构：([^。]+)。", body)
        if issuer and AUTHORITY.search(issuer[1]):
            add("authority_in_issuer_field", "issuer", issuer[1], 18)
    for rule, pattern, points in (
        ("market_event", MARKET_EVENT, 22),
        ("macro_event", ECONOMIC_EVENT, 16),
        ("industry_topic", INDUSTRY, 5),
    ):
        match = pattern.search(title)
        if match:
            add(rule, "title", match[0], points)
    commentary = COMMENTARY.search(title)
    if not official_policy and commentary:
        add("commentary_or_roundup", "title", commentary[0], -6)
    if not authority and not decision:
        match = AUTHORITY.search(body)
        if match and not any(reason["field"] == "issuer" for reason in reasons):
            add("authority_mentioned_in_excerpt", "body", match[0], 2)
    return max(0, min(100, sum(reason["points"] for reason in reasons))), reasons


def score_document(db, document):
    score, reasons = importance(document)
    db.execute("""INSERT INTO document_scores VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        ON CONFLICT(document_id, rule_version) DO UPDATE SET
        importance_score=excluded.importance_score, reasons_json=excluded.reasons_json,
        scored_at=excluded.scored_at""",
        (document["id"], RULE_VERSION, score, json.dumps(reasons, ensure_ascii=False)))


def rescore_documents(db):
    with db:
        rows = db.execute("SELECT id, source, title, body FROM documents")
        count = 0
        for row in rows:
            score_document(db, row)
            count += 1
    return count
