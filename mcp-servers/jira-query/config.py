"""Jira 查詢工具 - 設定檔管理

從 .env 檔案或環境變數讀取 Jira 認證資訊。
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


@dataclass
class JiraConfig:
    """Jira 連線設定。"""

    base_url: str
    email: str
    api_token: str

    @property
    def auth(self) -> tuple:
        """回傳 Basic Auth 所需的 (email, api_token) tuple。"""
        return (self.email, self.api_token)

    @property
    def api_url(self) -> str:
        """回傳 REST API v3 的 base URL。"""
        return f"{self.base_url.rstrip('/')}/rest/api/3"

    @property
    def browse_url(self) -> str:
        """回傳 Jira ticket 瀏覽連結的 base URL。"""
        return f"{self.base_url.rstrip('/')}/browse"


def load_config(env_path: str = None) -> JiraConfig:
    """載入 Jira 設定。

    優先從指定的 .env 檔案讀取，否則從環境變數讀取。

    Args:
        env_path: .env 檔案路徑。若為 None，嘗試載入同目錄下的 .env。

    Returns:
        JiraConfig 實例。

    Raises:
        SystemExit: 若缺少必要的設定值。
    """
    # 嘗試載入 .env 檔案
    if load_dotenv is not None:
        if env_path:
            load_dotenv(env_path)
        else:
            # 嘗試從本檔案所在目錄載入 .env
            default_env = Path(__file__).parent / ".env"
            if default_env.exists():
                load_dotenv(default_env)

    base_url = os.environ.get("JIRA_BASE_URL", "").strip()
    email = os.environ.get("JIRA_EMAIL", "").strip()
    api_token = os.environ.get("JIRA_API_TOKEN", "").strip()

    missing = []
    if not base_url:
        missing.append("JIRA_BASE_URL")
    if not email:
        missing.append("JIRA_EMAIL")
    if not api_token:
        missing.append("JIRA_API_TOKEN")

    if missing:
        print(f"錯誤：缺少以下環境變數：{', '.join(missing)}", file=sys.stderr)
        print("請建立 .env 檔案或設定環境變數。參考 .env.example。", file=sys.stderr)
        sys.exit(1)

    return JiraConfig(base_url=base_url, email=email, api_token=api_token)
