"""Expose the local finance evidence tools over MCP stdio."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from typing_extensions import NotRequired, TypedDict

from agent import run_tool
from documents import DEFAULT_DB

DocumentKind = Literal["news", "policy", "announcement"]
StockCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
DateString = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
Phrase = Annotated[str, Field(min_length=1, max_length=60)]
Phrases = Annotated[list[Phrase], Field(max_length=4)]
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class Topic(TypedDict):
    name: Phrase
    direct: NotRequired[Phrases]
    background: NotRequired[Phrases]


def create_server(db_path=DEFAULT_DB):
    server = MCPServer("stock-watch")
    db_uri = db_path.resolve().as_uri() + "?mode=ro"

    def call_local(tool, **arguments):
        arguments = {key: value for key, value in arguments.items() if value is not None}
        try:
            with closing(sqlite3.connect(db_uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                return run_tool(db, tool, arguments)
        except (ValueError, OverflowError) as exc:
            raise ToolError(f"查询参数无效：{exc}") from exc
        except sqlite3.OperationalError as exc:
            raise ToolError("无法查询本地资料库。请确认资料库已初始化且可以读取。") from exc

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def search_topic_evidence(
        topics: Annotated[list[Topic], Field(min_length=1, max_length=5)],
        since: DateString | None = None,
        until: DateString | None = None,
        kind: DocumentKind | None = None,
        sources: list[str] | None = None,
        limit: Annotated[int, Field(ge=1, le=3)] = 2,
    ) -> dict[str, Any]:
        """按题材查本地证据，分别返回直接命中、背景命中、原文引用和资料覆盖。

        direct 省略时使用题材名称。background 填行业背景词。日期为北京时间，
        包含起止日，默认查询截至今天的 14 天。关键词匹配本身不证明行情成因。
        """
        return call_local("search_topic_evidence", topics=topics, since=since, until=until,
                          kind=kind, sources=sources, limit=limit)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def search_documents(
        query: str = "",
        stock_code: StockCode | None = None,
        since: DateString | None = None,
        until: DateString | None = None,
        sort: Literal["relevance", "recent", "importance"] = "relevance",
        source: str | None = None,
        sources: list[str] | None = None,
        kind: DocumentKind | None = None,
        match: Literal["all", "any"] = "all",
        limit: Annotated[int, Field(ge=1, le=12)] = 8,
    ) -> dict[str, Any]:
        """按关键词、股票代码、日期和来源查询本地公告、新闻或政策，返回文档 ID 和原文链接。

        日期为北京时间，包含起止日。仅按代码、日期或来源过滤时可省略关键词。
        """
        return {"documents": call_local("search_documents", query=query, stock_code=stock_code,
                                        since=since, until=until, sort=sort, source=source,
                                        sources=sources, kind=kind, match=match, limit=limit)}

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_document(
        document_id: Annotated[int, Field(gt=0, le=2**63 - 1)],
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """按本地文档 ID 返回摘录、证据类型及原文链接。需要续读时使用 next_offset。"""
        document = call_local("get_document", document_id=document_id, offset=offset)
        if document is None:
            raise ToolError(f"本地资料库中没有文档 {document_id}")
        return document

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_source_status(
        source: str | None = None, stock_code: StockCode | None = None,
    ) -> dict[str, Any]:
        """查询来源的本地覆盖、最近采集窗口及状态。股票代码仅用于巨潮个股公告。"""
        return {"sources": call_local("get_source_status", source=source, stock_code=stock_code)}

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="已有的 SQLite 资料库路径")
    args = parser.parse_args()
    create_server(args.db).run(transport="stdio")


if __name__ == "__main__":
    main()
