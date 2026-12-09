# MarketLens

面向 A 股的行情监控、财经资讯采集与证据研判 Agent。

```powershell
python -m pip install -r requirements.txt
python -X utf8 server.py
```

行情面板地址为 http://127.0.0.1:8765。运行采集命令后，SQLite 数据库会在 `document-data/` 下自动创建。使用 Qwen 问答功能时，在本地创建 `qwen_api_key.txt` 并填入自己的 API Key。评测用例中的文档 ID 对应原评测语料快照。

## A 股自选监控

使用腾讯 HTTP 行情，不使用 pytdx 或通达信节点。需要 Python 3.10+ 和 tzdata（Windows 时区数据）。

双击 start.bat，浏览器打开 http://127.0.0.1:8765 。保持命令窗口打开。
后端每3秒尝试批量查询一次，5秒超时，请求不会重叠。HTTP行情请求绕过系统代理。
自选列表保存在浏览器；图表从页面打开时开始采样，刷新页面后重置。
分钟K线由采样合成，可能遗漏区间高低价，尚未补充历史分时。
接口没有稳定性或延迟保障。网页分别显示接收时间和行情时间，休市时行情时间停留在最近报价。
交易时段判断尚未接入节假日日历。

2026-11-25 已实测7只预置股票返回报价；盘中3秒更新频率仍需交易时段验证。

## 巨潮公告入库与检索

在本目录运行。可由 Agent 直接执行两个 JSON 检索命令，也可导入同名 Python 函数。

```powershell
python -m pip install -r requirements.txt
python -X utf8 documents.py collect 002685 --days 7
python -X utf8 documents.py search_documents "异常波动" --stock-code 002685
python -X utf8 documents.py get_document 1
```

采集日期按北京时间计算，包含结束日。可用 `--end 2026-11-29` 重放样例窗口。检索返回文档 ID、日期、出处和正文摘录，Agent 用 ID 取得重点摘录并归纳要点。SQLite 默认保存在 `document-data`。PDF 临时下载后提取文字，磁盘上只保存最多 2400 字符的重点摘录、日期和原文链接。后续来源可调用 `ingest_document` 写入同一张表，按来源和来源 ID 去重，非 PDF 来源将 PDF 字段置空。

采集遇到 PDF 请求 403 或 429 时结束本批次并返回错误，已入库文档仍可查询。扫描件若没有文字层则报告错误，并保留可核对的原文链接。

## 其他采集来源

```powershell
python -X utf8 collect_sources.py --days 7
python -X utf8 collect_sources.py sse szse bse policy flash --days 7
python -X utf8 documents.py search_documents --source policy
```

各来源独立报告入库、重复和错误。交易所接口当前采集首屏，政策采集工信部政策文件归档并翻页，快讯保存中新网财经 RSS 提供的摘要。工信部和财联社头条会按日期翻页；其他来源的日期窗口只筛选当前返回的资料。所有来源共用原有 SQLite 库，也可用 `--db` 指定其他库。

沪市和北交所也可通过巨潮资讯采集。使用 `sse_cninfo`、`bse_cninfo`，数据库按独立来源记录，详情保留巨潮公告页面和 PDF 链接。

```powershell
python -X utf8 collect_sources.py sse_cninfo bse_cninfo --days 7
python -X utf8 documents.py search_documents --source bse_cninfo
```

## 检索、重要性及复测

```powershell
python -X utf8 documents.py search_documents "向特定对象发行股票 注册批复" --stock-code 002685
python -X utf8 documents.py search_documents --source cls_headlines --since 2026-11-30 --until 2026-11-30 --sort importance
python -X utf8 documents.py get_document 96
python -X utf8 documents.py rescore
python -X utf8 evaluation/run.py evaluation/current.json
```

搜索默认优先标题命中；仅匹配输入的关键词，支持包含结束日的日期范围。普通查询按相关性，资讯优先级查询用 `--sort importance`，纯时间列表用 `--sort recent`。数据库按证券代码、来源及发布日期建立索引。关键词匹配仍是字面子串检索。

重要性规则独立存于 `document_scores`，新入库自动评分，旧库可用 `rescore` 回填。详情包含分数、规则版本、命中字段、关键词和评分时间。财联社头条仅有标题等元数据，判断和搜索仅使用本地可用字段。

`evaluation/cases.json` 是固定题目和预期文档 ID，`baseline.json` 是改动前保存的原始结果，`after.json` 是同语料复测结果。两次报告都有语料与题集的 SHA-256 指纹。生成新结果请用独立文件，数据库更新后指纹与历史报告会不同。引用一致性表示检索结果的日期和链接与详情数据一致，不评判模型生成文字。基线不支持结束日期或重要性排序，相关题使用当时已有的筛选能力。

## 工信部政策归档补采

```powershell
python -X utf8 collect_sources.py policy --start 2026-11-01 --end 2026-11-30
python -X utf8 collect_sources.py policy --policy-category 通知 --start 2026-11-01 --end 2026-11-30
```

工信部归档按公布日期筛选，包含起止日，自动翻页至该范围末页。省略栏目时采集归档全部类型；可用 --help 查看支持的栏目。保留标题、日期、链接与重点摘录，重复运行按原文链接去重。财联社采集入口仍只读取官方头条新闻专题。

## 增量采集和来源状态

```powershell
python -X utf8 refresh_sources.py --loop
python -X utf8 refresh_sources.py cls_headlines
python -X utf8 refresh_sources.py cninfo --stock-code 002685 --stock-code 603960
python -X utf8 documents.py get_source_status --source policy
```

不带 --loop 只刷新一次。循环启动后各来源先刷新一次，随后分别在上次结束后等待：中新网财经 RSS 2 分钟，巨潮自选公告 5 分钟，工信部政策 60 分钟。财联社头条只按需运行。有错误的来源下一轮等待翻倍，其他来源继续。请只启动一个循环进程，以免重复访问上游。默认自选代码为 002685，可重复加 --stock-code 改选。

工信部和巨潮个股首次默认查近 7 个自然日，后续从最近一次成功的增量窗口结束日前一天开始补采。财联社头条按需运行，也可以指定日期回填。RSS 只检查当前列表，按最近两天筛选。所有方式沿用 SQLite 去重。

问答工具 get_source_status 和命令行都可查询本地库存、最近运行的请求日期范围、最近成功时间、新增数及错误。空的运行记录表示尚无采集日志，不代表没有库存。只有采集器可以联网更新；Agent 查询状态和资料时只读本地库。

财联社「头条新闻」专题历史补采示例：

```powershell
python -X utf8 collect_sources.py cls_headlines --start 2026-01-01 --end 2026-12-02
```

按专题的时间游标回翻，排除官网标记为电报的记录，并沿用文章 ID 去重。只保留标题、发布时间和原文链接。

## 中新网财经和中国政府网历史补采

```powershell
python -X utf8 archive_sources.py chinanews_archive --start 2026-01-01 --end 2026-12-02
python -X utf8 archive_sources.py gov_policy --start 2026-01-01 --end 2026-12-02
```

中新网财经从滚动新闻日归档筛财经稿，保留原标题、列表发布时间和链接。遇到已由中新网 RSS 入库的文章，沿用已有记录。中国政府网从国务院政策文件库按年翻页，采集国务院及国务院部门的网页政策，保存文件标题、日期、来源链接及搜索库提供的短摘录。两者都不下载 PDF。

## 重要性评分、查询方式和召回评测（finance-v2）

新版将官方政策来源、标题里的明确行动、官方发布机构、市场事件和宏观指标分开计分。媒体标题提及机构只计「提及」，不视为该机构发布。正文里单纯提到机构权重低，评论和要闻汇总适度降权。详情可查每条加减分理由，finance-v1 与 finance-v2 在评分表中并存。

```powershell
# 并列主题任选其一命中，限制为新闻，优先展示命中更多主题的记录
python -X utf8 documents.py search_documents "华为 昇腾 国产算力 英伟达" --kind news --match any --since 2026-11-19 --until 2026-12-02
# 只在政策候选里按重要性排
python -X utf8 documents.py search_documents --kind policy --since 2026-11-30 --until 2026-11-30 --sort importance
# 复跑扩容后的题集，使用新输出名保留基线
python -X utf8 evaluation/run.py evaluation/expanded_current.json --cases evaluation/cases_expanded.json
```

默认 all 要求每个原始关键词命中，any 表示任一原始关键词命中。关键词原样参与匹配，不补同义词或相关词。证据类型 title_only 表示库中只有标题，publisher_excerpt 表示官方索引摘要，excerpt 表示本站已有摘录；Agent 按对应证据回答。默认使用 FTS5 Trigram 找候选并用 SQLite 子串匹配复核，可显式选择 BM25。

扩容评测有 36 题，30 道标有参考文档、6 道预期为空。Recall@K 对每道有标准文档的题，计算前 K 条命中的标准文档占比后取题均值；报告还给出汇总文档比例、Hit@K、MRR@10、空结果判断和本地检索耗时。基线和复测使用同一批 32,997 条资料。标注是人工选取的局部参考集合，结果仅代表这批题，不是全库或模型问答准确率。

## 中文全文索引、BM25 和 Agent 端到端评测

```powershell
python -m pip install -r requirements.txt
python -X utf8 documents.py reindex
python -X utf8 documents.py search_documents "绿电直连 算力中心" --kind news --engine bm25
python -X utf8 agent.py "查一下云南绿电直连算力中心的报道" --engine bm25
python -X utf8 evaluation/run.py evaluation/bm25_current.json --engine bm25 --cases evaluation/cases_expanded.json
python -X utf8 evaluation/e2e.py evaluation/e2e_current.json --engine bm25
```

Jieba 中文分词补充财经词表，SQLite FTS5 对标题和本地可用的摘录建索引。只有标题的文档仅索引标题。BM25 的标题权重为 4、摘录为 1。日期与来源筛选、原词字面校验都在截取前 K 条之前应用。增删改触发脏记录，下次 BM25 查询自动同步。默认走 trigram；--engine keyword 是纯 instr 扫描基线，--engine bm25 是分词检索对照。

Agent 正常运行会将一轮问答的模型与工具耗时、检索和详情文档 ID、API 返回的 token 用量和异常类型记录到 document-data/agent_calls.jsonl。可用 --log 指定路径；日志省略 API Key、请求正文、提问全文及回答。端到端报告另存固定评测题的真实回答、自动检查结果和日志运行 ID。自动检查覆盖检索、读详情、引用、事实线索及空结果，不是完整人工事实核查。

## 按题材查证据

Agent 根据独立主题调用 search_topic_evidence，每个主题单独查询。直接关键词命中、仅背景命中和本地无命中分开返回，并提供本地资料覆盖。直接命中只表示结果和查询词匹配，不能证明是行情催化。相同标题规范化去重，跨主题共享同一文档引用；不同标题的改写转载仍可能同时出现。

```powershell
python -X utf8 topic_query.py 华为 昇腾 算力 英伟达 --kind news --since 2026-11-19 --until 2026-12-02
python -X utf8 agent.py "只查本地11月24日的新闻，华为鸿蒙和昇腾分别有什么消息？"
python -X utf8 evaluation/topics.py evaluation/topic_current.json
python -X utf8 evaluation/topics.py evaluation/topic_live_current.json --live
```

命令行的词默认作为直接关键词；Agent 工具还可以用用户原话中明示的关键词指定 direct 和 background；背景仍须来自用户明示的词语，检索层没有人工的同义词扩展表。评测用 20 个新案例分别检查结构化查询和真实模型的调用、引用与证据边界，属于小样本自动验收。工具日志的题材事件保留简短主题名和对应文档 ID，便于定位漏查。

## MCP 外部调用入口

MCP 客户端通过本地 stdio 启动 `mcp_server.py`，以只读方式查询现有 SQLite 资料库。客户端可以独立启动服务，无需打开网站或配置 Qwen API Key。检索沿用项目默认的关键词引擎。默认数据库为 `document-data/documents.sqlite3`，可用 `--db` 指定另一份已初始化的资料库。

在 `D:/Finance` 下安装项目的 MCP 依赖。

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\stock-watch\requirements-mcp.txt
```

在使用 `mcpServers` JSON 配置的客户端中添加以下配置。路径对应本工作区，换机器时请改成当地的绝对路径。

```json
{
  "mcpServers": {
    "stock-watch": {
      "command": "D:/Finance/.venv/Scripts/python.exe",
      "args": ["-B", "-X", "utf8", "D:/Finance/stock-watch/mcp_server.py"]
    }
  }
}
```

| 工具 | 返回 |
| --- | --- |
| `search_topic_evidence` | 各题材的直接命中、背景命中、本地覆盖及关联文档 |
| `search_documents` | 按关键词、证券代码、日期或来源过滤的 `documents` |
| `get_document` | 文档摘录、证据类型和原文链接，可用 `next_offset` 续读 |
| `get_source_status` | 日期覆盖和最近采集情况，放在 `sources` 列表 |

演示问题可以用「查询 2026 年 11 月 19 日到 12 月 2 日的本地新闻，算力有哪些直接证据？列出原文链接。」MCP 客户端可先调用 `search_topic_evidence`，再用返回的文档 ID 调用 `get_document` 核对。

## 自选提醒

从网站顶部打开「自选提醒」，对重点观察股设置封板、炸板、涨幅或跌幅越线、公告规则。每只股票的每类规则可保存一条。规则和触发记录保存在 `document-data/watch-alerts.sqlite3`，未读位置保存在当前浏览器。股票从观察列表移出后，已保存的规则仍可在提醒面板里移除。

封板按当天首次观察到的封单提醒。炸板和涨跌幅越线根据相邻的有效行情样本判断，短暂盘中波动可能被漏过。公告规则检查现有公告库，需由现有采集命令保持对应股票的公告入库，历史已入库公告不会因新建规则而触发。

## Redis 批量证据复盘

从网站顶部打开「批量复盘」，输入题材和最多 31 天的日期范围。网站提交任务后立即返回任务 ID，独立的 RQ Worker 逐日查询本地 SQLite，每天最多展示 3 条证据及原文链接。日期为自然日，结果取自查询时的本地库存。Redis 保存队列、进度和结果，失败后立即自动重试一次。页面展示最近最多 100 条任务，结果和失败记录保留 7 天。

在 `D:/Finance` 安装依赖并启动 Worker。网站和 Worker 默认连接 `redis://127.0.0.1:6379/0`，如需更改，请在启动两者前设置相同的 `STOCK_WATCH_REDIS_URL`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\stock-watch\requirements-redis.txt
.\.venv\Scripts\python.exe -X utf8 .\stock-watch\review_jobs.py
```

需要先运行 Redis。如果使用 Docker，可启动仅绑定本机的 Redis，并用命名卷保存 AOF 数据。网站仍按原方式启动，实际访问端口以启动窗口输出为准。

```powershell
docker run -d --name stock-watch-redis -p 127.0.0.1:6379:6379 -v stock-watch-redis:/data redis:8 redis-server --appendonly yes
```

网站使用 `POST /api/reviews` 提交任务，`GET /api/reviews` 查询历史，`GET /api/reviews/{id}` 查询进度和结果。可用「算力，2026-11-30 至 2026-12-02」演示。

去除词语扩展后的同题基准见 evaluation/expanded_literal.json 与 evaluation/expanded_bm25_literal.json。原有题集包含要求跨措辞召回的题目，所以新旧 Recall@K 的差值反映了字面约束的取舍。


## FTS5 Trigram 关键词加速

默认模式 trigram 使用基于 documents 的外部内容索引。数据库兼容时首次打开自动构建，新增、更新和删除在同一事务中同步；已有只读客户端可直接查询。先用字符索引找候选，再由 instr 复核原词，沿用现有字段权重、日期、来源和排序规则。短词缺少三字符索引时回退；any 中若含短词，整次查询回退，确保不会漏掉仅命中短词的文档。无关键词或索引不可用时也走原查询。

```powershell
python -X utf8 documents.py search_documents "算力券"
python -X utf8 documents.py search_documents "算力券" --engine keyword
python -X utf8 documents.py reindex_trigram
```
