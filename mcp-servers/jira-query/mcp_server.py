#!/usr/bin/env python3
"""Jira 查詢工具 - MCP Server

提供 Jira 搜尋與 ticket 詳情查詢工具給 Cursor IDE 及 Claude Code CLI 使用。
透過 MCP (Model Context Protocol) 讓 AI 對話中可以直接查詢 Jira。

使用方式：
    在 .cursor/mcp.json 或 ~/.claude.json 中註冊此 server。
"""

import sys
from pathlib import Path
from typing import Optional

# 將本檔案所在目錄加入 sys.path，以便找到同目錄的模組
sys.path.insert(0, str(Path(__file__).parent))

from mcp.server.fastmcp import FastMCP

from config import load_config
from jira_client import JiraClient, format_markdown

# 建立 MCP Server 實例
mcp = FastMCP(
    "jira-query",
    instructions="Jira Ticket 查詢工具 - 搜尋與查看 Ubiquiti Jira ticket",
)


def _get_client() -> JiraClient:
    """建立並回傳 JiraClient 實例。

    Returns:
        已設定好認證的 JiraClient。
    """
    config = load_config()
    return JiraClient(config)


@mcp.tool()
def search_jira(
    keyword: Optional[str] = None,
    label: Optional[str] = None,
    component: Optional[str] = None,
    jql: Optional[str] = None,
    project: Optional[str] = None,
    issue_type: Optional[str] = None,
    max_results: int = 50,
    detail: bool = False,
) -> str:
    """搜尋 Jira ticket。

    支援多種搜尋模式，可組合使用。回傳 Markdown 格式的表格。

    Args:
        keyword: 在 summary 和 description 中搜尋的關鍵字，例如 "[UDM-Beast]"。
        label: 依 Jira label 篩選。
        component: 依 component 篩選。
        jql: 自訂 JQL 查詢字串（使用此參數時忽略其他篩選條件）。
        project: 限定搜尋的專案，多個以逗號分隔，例如 "UOF,NET"。
        issue_type: Issue 類型篩選，例如 "Bug"。
        max_results: 最多回傳幾筆結果，預設 50。
        detail: 是否顯示詳細欄位（Priority, Assignee, Version 等）。

    Returns:
        Markdown 格式的搜尋結果表格。
    """
    client = _get_client()

    # 將逗號分隔的專案字串轉為列表
    project_list = None
    if project:
        project_list = [p.strip() for p in project.split(",") if p.strip()]

    try:
        issues = client.search(
            keyword=keyword,
            label=label,
            component=component,
            jql=jql,
            project=project_list,
            issue_type=issue_type,
            max_results=max_results,
            detail=detail,
        )
    except Exception as e:
        return f"搜尋失敗：{e}"

    return format_markdown(issues, detail=detail)


@mcp.tool()
def get_jira_ticket(ticket_key: str) -> str:
    """取得單一 Jira ticket 的詳細資訊。

    Args:
        ticket_key: Ticket key，例如 "UOF-4100"。

    Returns:
        Markdown 格式的 ticket 詳細資訊。
    """
    client = _get_client()

    try:
        issue = client.get_ticket(ticket_key)
    except Exception as e:
        return f"取得 ticket 失敗：{e}"

    return format_markdown([issue], detail=True)


if __name__ == "__main__":
    mcp.run()
