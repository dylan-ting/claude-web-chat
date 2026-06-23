"""Jira 查詢工具 - 核心 API 客戶端

使用 Jira REST API v3 進行 ticket 搜尋與詳情查詢，
並將結果格式化為 Markdown 表格輸出。
"""

import logging
from typing import Dict, List, Optional

import requests

from config import JiraConfig

logger = logging.getLogger(__name__)

# requests timeout: (connect, read) — 避免 Jira API hang 住整個 MCP server
REQUEST_TIMEOUT = (10, 30)

# Jira API 搜尋時要取回的欄位
BASIC_FIELDS = ["summary", "status", "issuetype"]
DETAIL_FIELDS = BASIC_FIELDS + [
    "priority",
    "assignee",
    "versions",        # Affects Version
    "fixVersions",     # Fix Version
    "created",
    "updated",
    "components",
    "labels",
    "resolution",
]


class JiraClient:
    """Jira REST API v3 客戶端。

    提供搜尋、取得單一 ticket 詳情等功能。

    Args:
        config: JiraConfig 實例，包含認證資訊。
    """

    def __init__(self, config: JiraConfig):
        self.config = config
        self.session = requests.Session()
        self.session.auth = config.auth
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    def search(
        self,
        keyword: Optional[str] = None,
        label: Optional[str] = None,
        component: Optional[str] = None,
        jql: Optional[str] = None,
        project: Optional[List[str]] = None,
        issue_type: Optional[str] = None,
        max_results: int = 50,
        detail: bool = False,
    ) -> List[Dict]:
        """搜尋 Jira ticket。

        支援多種搜尋模式，可組合使用：
        - 關鍵字搜尋（summary/description）
        - 標籤搜尋
        - 元件搜尋
        - 自訂 JQL
        - 專案篩選
        - Issue 類型篩選

        Args:
            keyword: 在 summary 和 description 中搜尋的關鍵字。
            label: 依 Jira label 篩選。
            component: 依 component 篩選。
            jql: 自訂 JQL 查詢字串（使用此參數時忽略其他篩選條件）。
            project: 限定搜尋的專案列表，例如 ["UOF", "NET"]。
            issue_type: Issue 類型篩選，例如 "Bug"。
            max_results: 最多回傳幾筆結果，預設 50。
            detail: 是否取回詳細欄位。

        Returns:
            包含 ticket 資訊的 dict 列表。
        """
        if jql:
            query = jql
        else:
            query = self._build_jql(
                keyword=keyword,
                label=label,
                component=component,
                project=project,
                issue_type=issue_type,
            )

        fields = DETAIL_FIELDS if detail else BASIC_FIELDS
        logger.info("JQL 查詢: %s", query)

        issues = []
        next_page_token = None

        while True:
            payload = {
                "jql": query,
                "maxResults": min(max_results - len(issues), 100),
                "fields": fields,
            }
            if next_page_token:
                payload["nextPageToken"] = next_page_token

            # Jira Cloud 已廢棄 GET /search，改用 POST /search/jql（cursor 分頁）
            response = self.session.post(
                f"{self.config.api_url}/search/jql",
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()

            for issue in data.get("issues", []):
                issues.append(self._parse_issue(issue, detail=detail))

            # 新版 API 用 nextPageToken + isLast 做分頁
            is_last = data.get("isLast", True)
            next_page_token = data.get("nextPageToken")

            if is_last or len(issues) >= max_results or not next_page_token:
                break

        logger.info("共找到 %d 筆結果", len(issues))
        return issues

    def get_ticket(self, ticket_key: str) -> Dict:
        """取得單一 ticket 的詳細資訊。

        Args:
            ticket_key: Ticket key，例如 "UOF-4100"。

        Returns:
            包含 ticket 詳細資訊的 dict。
        """
        response = self.session.get(
            f"{self.config.api_url}/issue/{ticket_key}",
            params={"fields": DETAIL_FIELDS},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        issue = response.json()
        return self._parse_issue(issue, detail=True)

    def _build_jql(
        self,
        keyword: Optional[str] = None,
        label: Optional[str] = None,
        component: Optional[str] = None,
        project: Optional[List[str]] = None,
        issue_type: Optional[str] = None,
    ) -> str:
        """組合 JQL 查詢字串。

        Args:
            keyword: 關鍵字。
            label: 標籤。
            component: 元件。
            project: 專案列表。
            issue_type: Issue 類型。

        Returns:
            JQL 查詢字串。
        """
        conditions = []

        if project:
            project_str = ", ".join(project)
            conditions.append(f"project in ({project_str})")

        if keyword:
            # 用雙引號包住關鍵字，支援特殊字元如 [UDM-Beast]
            escaped = keyword.replace('"', '\\"')
            conditions.append(f'summary ~ "{escaped}" OR description ~ "{escaped}"')

        if label:
            conditions.append(f'labels = "{label}"')

        if component:
            conditions.append(f'component = "{component}"')

        if issue_type:
            conditions.append(f'issuetype = "{issue_type}"')

        if not conditions:
            # 預設搜尋所有 bug
            conditions.append('issuetype = Bug')

        jql = " AND ".join(f"({c})" for c in conditions)
        jql += " ORDER BY created DESC"
        return jql

    def _parse_issue(self, issue: Dict, detail: bool = False) -> Dict:
        """解析 Jira API 回傳的 issue 資料。

        Args:
            issue: Jira API 回傳的原始 issue dict。
            detail: 是否解析詳細欄位。

        Returns:
            整理過的 ticket 資訊 dict。
        """
        key = issue["key"]
        fields = issue.get("fields", {})

        result = {
            "key": key,
            "summary": fields.get("summary", ""),
            "link": f"{self.config.browse_url}/{key}",
            "type": self._safe_get_name(fields.get("issuetype")),
            "status": self._safe_get_name(fields.get("status")),
        }

        if detail:
            result.update({
                "priority": self._safe_get_name(fields.get("priority")),
                "assignee": self._safe_get_name(fields.get("assignee"), key="displayName"),
                "components": ", ".join(
                    c.get("name", "") for c in (fields.get("components") or [])
                ),
                "labels": ", ".join(fields.get("labels") or []),
                "affects_versions": ", ".join(
                    v.get("name", "") for v in (fields.get("versions") or [])
                ),
                "fix_versions": ", ".join(
                    v.get("name", "") for v in (fields.get("fixVersions") or [])
                ),
                "resolution": self._safe_get_name(fields.get("resolution")),
                "created": self._format_date(fields.get("created")),
                "updated": self._format_date(fields.get("updated")),
            })

        return result

    @staticmethod
    def _safe_get_name(obj: Optional[Dict], key: str = "name") -> str:
        """安全地從 dict 中取出名稱欄位。

        Args:
            obj: 可能為 None 的 dict。
            key: 要取出的 key 名稱。

        Returns:
            欄位值或 "N/A"。
        """
        if obj is None:
            return "N/A"
        return obj.get(key, "N/A")

    @staticmethod
    def _format_date(date_str: Optional[str]) -> str:
        """格式化 Jira 日期字串，只取日期部分。

        Args:
            date_str: ISO 格式日期字串，例如 "2024-01-15T10:30:00.000+0000"。

        Returns:
            格式化後的日期字串，例如 "2024-01-15"。
        """
        if not date_str:
            return "N/A"
        return date_str[:10]


def format_markdown(issues: List[Dict], detail: bool = False) -> str:
    """將 ticket 列表格式化為 Markdown 表格。

    Args:
        issues: ticket 資訊 dict 的列表。
        detail: 是否輸出詳細欄位。

    Returns:
        Markdown 格式的表格字串。
    """
    if not issues:
        return "沒有找到符合條件的 ticket。"

    if detail:
        headers = [
            "Key", "Summary", "Status", "Priority", "Assignee",
            "Components", "Labels", "Affects Version", "Fix Version",
            "Resolution", "Created", "Updated", "Link",
        ]
        rows = []
        for issue in issues:
            rows.append([
                issue["key"],
                _truncate(issue["summary"], 60),
                issue.get("status", "N/A"),
                issue.get("priority", "N/A"),
                issue.get("assignee", "N/A"),
                issue.get("components", ""),
                issue.get("labels", ""),
                issue.get("affects_versions", ""),
                issue.get("fix_versions", ""),
                issue.get("resolution", "N/A"),
                issue.get("created", "N/A"),
                issue.get("updated", "N/A"),
                issue["link"],
            ])
    else:
        headers = ["Key", "Type", "Summary", "Status", "Link"]
        rows = []
        for issue in issues:
            rows.append([
                issue["key"],
                issue.get("type", "N/A"),
                _truncate(issue["summary"], 80),
                issue.get("status", "N/A"),
                issue["link"],
            ])

    # 計算每欄最大寬度
    col_widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            col_widths[i] = max(col_widths[i], len(str(cell)))

    # 建立表格
    lines = []

    # 表頭
    header_line = "| " + " | ".join(
        h.ljust(col_widths[i]) for i, h in enumerate(headers)
    ) + " |"
    lines.append(header_line)

    # 分隔線
    sep_line = "| " + " | ".join(
        "-" * col_widths[i] for i in range(len(headers))
    ) + " |"
    lines.append(sep_line)

    # 資料列
    for row in rows:
        data_line = "| " + " | ".join(
            str(cell).ljust(col_widths[i]) for i, cell in enumerate(row)
        ) + " |"
        lines.append(data_line)

    # 統計摘要
    lines.append("")
    lines.append(f"共 {len(issues)} 筆結果")

    return "\n".join(lines)


def _truncate(text: str, max_len: int) -> str:
    """截斷過長的文字。

    Args:
        text: 原始文字。
        max_len: 最大長度。

    Returns:
        截斷後的文字，超過長度時加上 "..."。
    """
    if len(text) <= max_len:
        return text
    return text[:max_len - 3] + "..."
