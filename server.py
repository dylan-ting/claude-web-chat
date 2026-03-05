#!/usr/bin/env python3
"""Claude Web Chat Bridge — FastAPI + WebSocket + Claude Code CLI

自架在 Mac 上的 web chat server，支援密碼認證、多對話 session、
Claude Code 上下文延續。透過公司 VPN 從 iPhone Safari 安全使用。

使用方式：
    python server.py
    # 或
    uvicorn server:app --host 0.0.0.0 --port 8080
"""

import asyncio
import fcntl
import json
import logging
import os
import pty
import secrets
import shlex
import signal
import struct
import subprocess
import sys
import termios
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import aiosqlite
from dotenv import load_dotenv
from fastapi import (
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# ── 設定 ──────────────────────────────────────────────────────

load_dotenv(Path(__file__).parent / ".env")

CLAUDE_CLI: str = os.environ.get("CLAUDE_CLI", "/opt/homebrew/bin/claude")
CLAUDE_WORKDIR: str = os.environ.get("CLAUDE_WORKDIR", str(Path.home() / "SqaCI"))
CLAUDE_TIMEOUT: int = int(os.environ.get("CLAUDE_TIMEOUT", "300"))
HOST: str = os.environ.get("HOST", "0.0.0.0")
PORT: int = int(os.environ.get("PORT", "8080"))
AUTH_PASSWORD: str = os.environ.get("AUTH_PASSWORD", "")
TOKEN_EXPIRY_HOURS: int = int(os.environ.get("TOKEN_EXPIRY_HOURS", "168"))  # 7 天
DB_PATH: Path = Path(__file__).parent / "data" / "chat.db"
ALLOWED_COMMANDS: list[str] = [
    cmd.strip() for cmd in
    os.environ.get(
        "ALLOWED_COMMANDS",
        "ls,cat,head,tail,grep,find,wc,df,du,free,ps,uptime,whoami,pwd,echo,date,"
        "ssh,scp,ping,curl,wget,git,docker,sqaci,python,python3,pip,npm,node"
    ).split(",")
    if cmd.strip()
]
SHELL_PATH: str = os.environ.get("SHELL_PATH", os.environ.get("SHELL", "/bin/bash"))
CMD_TIMEOUT: int = int(os.environ.get("CMD_TIMEOUT", "60"))
CLAUDE_ALLOWED_TOOLS: str = os.environ.get(
    "CLAUDE_ALLOWED_TOOLS",
    "mcp__jira-query__search_jira,mcp__jira-query__get_jira_ticket",
)

if not AUTH_PASSWORD:
    print("\033[31m❌ AUTH_PASSWORD 未設定！請在 .env 中設定密碼。\033[0m")
    print("\033[33m   執行 setup.sh 會自動產生密碼。\033[0m")
    sys.exit(1)

# ── Logging（Terminal 同步顯示）──────────────────────────────

logging.basicConfig(
    format="%(asctime)s %(message)s",
    datefmt="%H:%M:%S",
    level=logging.INFO,
    stream=sys.stdout,
)
logger = logging.getLogger("claude-web-chat")

CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
DIM = "\033[2m"
RESET = "\033[0m"
BOLD = "\033[1m"


def terminal_log_user(message: str) -> None:
    """在 terminal 印出使用者輸入。"""
    print(f"\n{CYAN}{BOLD}📱 You:{RESET} {message}", flush=True)


def terminal_log_claude(message: str) -> None:
    """在 terminal 印出 Claude 的回應。"""
    # 只印前 500 字，避免洗版
    preview = message[:500] + ("..." if len(message) > 500 else "")
    print(f"{GREEN}{BOLD}🤖 Claude:{RESET}\n{preview}\n", flush=True)


def terminal_log_status(message: str) -> None:
    """在 terminal 印出狀態訊息。"""
    print(f"{DIM}   {message}{RESET}", flush=True)


# ══════════════════════════════════════════════════════════════
#  Auth — 密碼認證 + Token + 暴力破解防護
# ══════════════════════════════════════════════════════════════

_auth_tokens: dict[str, float] = {}  # token -> expiry timestamp
_failed_attempts: dict[str, list[float]] = {}  # ip -> [timestamps]
MAX_ATTEMPTS: int = 5
LOCKOUT_SECONDS: int = 300  # 5 分鐘


def _is_locked_out(ip: str) -> bool:
    """檢查 IP 是否因多次失敗而被鎖定。"""
    now = time.time()
    attempts = _failed_attempts.get(ip, [])
    recent = [t for t in attempts if now - t < LOCKOUT_SECONDS]
    _failed_attempts[ip] = recent
    return len(recent) >= MAX_ATTEMPTS


def _record_failed_attempt(ip: str) -> None:
    """記錄一次失敗的登入嘗試。"""
    if ip not in _failed_attempts:
        _failed_attempts[ip] = []
    _failed_attempts[ip].append(time.time())


def _create_token() -> str:
    """建立新的認證 token。"""
    token = secrets.token_urlsafe(32)
    expiry = time.time() + TOKEN_EXPIRY_HOURS * 3600
    _auth_tokens[token] = expiry
    return token


def _validate_token(token: Optional[str]) -> bool:
    """驗證 token 是否有效。"""
    if not token or token not in _auth_tokens:
        return False
    if time.time() > _auth_tokens[token]:
        del _auth_tokens[token]
        return False
    return True


def _cleanup_expired_tokens() -> None:
    """清除過期的 token。"""
    now = time.time()
    expired = [t for t, exp in _auth_tokens.items() if now > exp]
    for t in expired:
        del _auth_tokens[t]


def _get_token(request: Request) -> Optional[str]:
    """從 request cookie 取出 auth token。"""
    return request.cookies.get("auth_token")


def require_auth(request: Request) -> None:
    """驗證請求是否已認證，未認證則拋出 401。"""
    token = _get_token(request)
    if not _validate_token(token):
        raise HTTPException(status_code=401, detail="未認證")


# ══════════════════════════════════════════════════════════════
#  Database — SQLite (aiosqlite)
# ══════════════════════════════════════════════════════════════

async def init_db() -> None:
    """初始化 SQLite 資料庫。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(str(DB_PATH)) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                claude_session_id TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_session
            ON messages(session_id, timestamp)
        """)
        await db.commit()


async def db_create_session(name: str = "新對話") -> dict:
    """建立新的對話 session。"""
    session_id = str(uuid.uuid4())[:8]
    now = datetime.now().isoformat()
    async with aiosqlite.connect(str(DB_PATH)) as db:
        await db.execute(
            "INSERT INTO sessions (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (session_id, name, now, now),
        )
        await db.commit()
    return {
        "id": session_id,
        "name": name,
        "created_at": now,
        "updated_at": now,
        "claude_session_id": None,
    }


async def db_get_sessions() -> list[dict]:
    """取得所有 session，依最近更新排序。"""
    async with aiosqlite.connect(str(DB_PATH)) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, name, created_at, updated_at, claude_session_id "
            "FROM sessions ORDER BY updated_at DESC"
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def db_get_session(session_id: str) -> Optional[dict]:
    """取得單一 session。"""
    async with aiosqlite.connect(str(DB_PATH)) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, name, created_at, updated_at, claude_session_id "
            "FROM sessions WHERE id = ?",
            (session_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def db_delete_session(session_id: str) -> bool:
    """刪除 session 及其所有訊息。"""
    async with aiosqlite.connect(str(DB_PATH)) as db:
        await db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        cursor = await db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        await db.commit()
        return cursor.rowcount > 0


async def db_rename_session(session_id: str, name: str) -> bool:
    """重新命名 session。"""
    now = datetime.now().isoformat()
    async with aiosqlite.connect(str(DB_PATH)) as db:
        cursor = await db.execute(
            "UPDATE sessions SET name = ?, updated_at = ? WHERE id = ?",
            (name, now, session_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def db_update_claude_session_id(session_id: str, claude_session_id: str) -> None:
    """儲存 Claude CLI 的 session ID，用於 --resume。"""
    now = datetime.now().isoformat()
    async with aiosqlite.connect(str(DB_PATH)) as db:
        await db.execute(
            "UPDATE sessions SET claude_session_id = ?, updated_at = ? WHERE id = ?",
            (claude_session_id, now, session_id),
        )
        await db.commit()


async def db_add_message(session_id: str, role: str, content: str) -> dict:
    """新增一則訊息到 session。"""
    now = datetime.now().isoformat()
    async with aiosqlite.connect(str(DB_PATH)) as db:
        cursor = await db.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
            (session_id, role, content, now),
        )
        await db.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (now, session_id),
        )
        await db.commit()
        return {
            "id": cursor.lastrowid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "timestamp": now,
        }


async def db_get_messages(session_id: str) -> list[dict]:
    """取得 session 的所有訊息。"""
    async with aiosqlite.connect(str(DB_PATH)) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, session_id, role, content, timestamp "
            "FROM messages WHERE session_id = ? ORDER BY timestamp ASC",
            (session_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def db_count_messages(session_id: str) -> int:
    """計算 session 的訊息數量。"""
    async with aiosqlite.connect(str(DB_PATH)) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ?",
            (session_id,),
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def db_auto_name_session(session_id: str, first_message: str) -> str:
    """根據第一則訊息自動命名 session。"""
    name = first_message.strip()[:30]
    if len(first_message.strip()) > 30:
        name += "..."
    await db_rename_session(session_id, name)
    return name


# ══════════════════════════════════════════════════════════════
#  Shell Command Execution (! prefix)
# ══════════════════════════════════════════════════════════════

def _is_command_allowed(cmd_line: str) -> bool:
    """Check if the base command is in the whitelist.

    Args:
        cmd_line: The full command line string.

    Returns:
        True if the base command is allowed.
    """
    try:
        parts = shlex.split(cmd_line)
    except ValueError:
        parts = cmd_line.strip().split()
    if not parts:
        return False
    base_cmd = os.path.basename(parts[0])
    return base_cmd in ALLOWED_COMMANDS


async def run_shell_command(
    cmd_line: str, websocket: WebSocket,
) -> tuple[str, int]:
    """Execute a shell command and stream output via WebSocket.

    Args:
        cmd_line: Shell command to execute.
        websocket: WebSocket connection for streaming output.

    Returns:
        Tuple of (output text, exit code).
    """
    env = os.environ.copy()
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "")

    try:
        process = await asyncio.create_subprocess_shell(
            cmd_line,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=CLAUDE_WORKDIR,
            env=env,
        )

        output_parts: list[str] = []

        async def read_output() -> None:
            while True:
                line = await process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace")
                output_parts.append(text)
                await websocket.send_json({"type": "cmd_output", "text": text})

        try:
            await asyncio.wait_for(read_output(), timeout=CMD_TIMEOUT)
        except asyncio.TimeoutError:
            process.kill()
            timeout_msg = f"\n⏰ 命令超時（{CMD_TIMEOUT}秒）"
            output_parts.append(timeout_msg)
            await websocket.send_json({"type": "cmd_output", "text": timeout_msg})

        await process.wait()

        result = "".join(output_parts).rstrip()
        exit_code = process.returncode or 0

        await websocket.send_json({"type": "cmd_done", "exit_code": exit_code})
        terminal_log_status(f"⚡ Exit code: {exit_code}")

        return result, exit_code

    except Exception as e:
        error_msg = f"❌ 命令執行錯誤: {e}"
        await websocket.send_json({"type": "cmd_output", "text": error_msg})
        await websocket.send_json({"type": "cmd_done", "exit_code": 1})
        return error_msg, 1


# ══════════════════════════════════════════════════════════════
#  FastAPI App
# ══════════════════════════════════════════════════════════════

app = FastAPI(title="Claude Web Chat Bridge")

static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.on_event("startup")
async def startup() -> None:
    """伺服器啟動時初始化資料庫。"""
    await init_db()
    _cleanup_expired_tokens()
    terminal_log_status("📦 Database initialized")


# ── 頁面路由 ──────────────────────────────────────────────────

@app.get("/")
async def index():
    """回傳主頁面（登入 + Chat 由前端 JS 切換）。"""
    return FileResponse(str(static_dir / "index.html"))


@app.get("/health")
async def health():
    """健康檢查。"""
    return {"status": "ok", "claude_cli": CLAUDE_CLI, "workdir": CLAUDE_WORKDIR}


# ── 認證 API ──────────────────────────────────────────────────

@app.post("/api/login")
async def login(request: Request):
    """密碼登入。"""
    ip = request.client.host

    if _is_locked_out(ip):
        raise HTTPException(
            status_code=429,
            detail="嘗試次數過多，請等待 5 分鐘後重試",
        )

    body = await request.json()
    password = body.get("password", "")
    terminal_log_status(f"🔑 Login attempt from {ip}, pw_len={len(password)}, expected_len={len(AUTH_PASSWORD)}, match={password == AUTH_PASSWORD}")

    if password != AUTH_PASSWORD:
        _record_failed_attempt(ip)
        attempts = _failed_attempts.get(ip, [])
        recent = [t for t in attempts if time.time() - t < LOCKOUT_SECONDS]
        remaining = MAX_ATTEMPTS - len(recent)
        terminal_log_status(f"🔒 登入失敗: {ip} (剩餘 {remaining} 次)")
        raise HTTPException(
            status_code=401,
            detail=f"密碼錯誤（剩餘 {max(0, remaining)} 次嘗試）",
        )

    # 登入成功，清除失敗紀錄
    _failed_attempts.pop(ip, None)
    token = _create_token()

    response = JSONResponse({"ok": True})
    response.set_cookie(
        key="auth_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=TOKEN_EXPIRY_HOURS * 3600,
        path="/",
    )
    terminal_log_status(f"🔐 登入成功: {ip}")
    return response


@app.post("/api/logout")
async def logout(request: Request):
    """登出，清除 token。"""
    token = _get_token(request)
    if token and token in _auth_tokens:
        del _auth_tokens[token]
    response = JSONResponse({"ok": True})
    response.delete_cookie("auth_token", path="/")
    return response


@app.get("/api/auth/check")
async def auth_check(request: Request):
    """檢查認證狀態。"""
    token = _get_token(request)
    return {"authenticated": _validate_token(token)}


# ── Session CRUD API ──────────────────────────────────────────

@app.get("/api/sessions")
async def list_sessions(request: Request):
    """列出所有對話 session。"""
    require_auth(request)
    return await db_get_sessions()


@app.post("/api/sessions")
async def create_session_route(request: Request):
    """建立新的對話 session。"""
    require_auth(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = body.get("name", "新對話")
    session = await db_create_session(name)
    return session


@app.delete("/api/sessions/{session_id}")
async def delete_session_route(session_id: str, request: Request):
    """刪除對話 session。"""
    require_auth(request)
    ok = await db_delete_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True}


@app.patch("/api/sessions/{session_id}")
async def rename_session_route(session_id: str, request: Request):
    """重新命名對話 session。"""
    require_auth(request)
    body = await request.json()
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    ok = await db_rename_session(session_id, name)
    if not ok:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True}


@app.get("/api/sessions/{session_id}/messages")
async def get_messages_route(session_id: str, request: Request):
    """取得 session 的所有訊息。"""
    require_auth(request)
    return await db_get_messages(session_id)


# ══════════════════════════════════════════════════════════════
#  Claude Code CLI 橋接
# ══════════════════════════════════════════════════════════════

async def run_claude_streaming(
    message: str,
    websocket: WebSocket,
    session_id: str,
) -> tuple[str, Optional[str]]:
    """呼叫 Claude Code CLI 並串流回應。

    Args:
        message: 使用者輸入的訊息。
        websocket: WebSocket 連線，用於推送回應。
        session_id: 對話 session ID（用於 --resume）。

    Returns:
        (完整回應文字, Claude CLI session ID)。
    """
    env = os.environ.copy()
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "")

    cmd = [
        CLAUDE_CLI,
        "-p", message,
        "--output-format", "stream-json",
        "--verbose",
    ]

    # 自動授權 MCP 工具（免互動審核）
    if CLAUDE_ALLOWED_TOOLS:
        for tool in CLAUDE_ALLOWED_TOOLS.split(","):
            tool = tool.strip()
            if tool:
                cmd.extend(["--allowedTools", tool])

    # 檢查是否有 Claude session ID 可以 --resume
    session = await db_get_session(session_id)
    if session and session.get("claude_session_id"):
        cmd.extend(["--resume", session["claude_session_id"]])
        terminal_log_status(f"🔄 Resume: {session['claude_session_id'][:16]}...")

    terminal_log_status(f"執行: claude -p \"{message[:80]}{'...' if len(message) > 80 else ''}\"")

    claude_session_id: Optional[str] = None

    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=CLAUDE_WORKDIR,
            env=env,
        )

        full_response: list[str] = []
        buffer = ""

        async def read_stream() -> None:
            nonlocal buffer, claude_session_id
            while True:
                chunk = await process.stdout.read(4096)
                if not chunk:
                    break
                buffer += chunk.decode("utf-8", errors="replace")

                # stream-json 每行是一個 JSON object
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue

                    try:
                        data = json.loads(line)
                        msg_type = data.get("type", "")

                        # 從任何訊息中擷取 session_id
                        for key in ("session_id", "sessionId", "conversationId"):
                            if key in data and data[key]:
                                claude_session_id = str(data[key])

                        if msg_type == "assistant" and "message" in data:
                            content = data["message"]
                            text = (
                                _extract_text_from_content(content)
                                if isinstance(content, dict)
                                else str(content)
                            )
                            if text:
                                full_response.append(text)
                                await websocket.send_json({
                                    "type": "content",
                                    "text": text,
                                })

                        elif msg_type == "content_block_delta":
                            text = data.get("delta", {}).get("text", "")
                            if text:
                                full_response.append(text)
                                await websocket.send_json({
                                    "type": "delta",
                                    "text": text,
                                })

                        elif msg_type == "content_block_start":
                            text = data.get("content_block", {}).get("text", "")
                            if text:
                                full_response.append(text)
                                await websocket.send_json({
                                    "type": "delta",
                                    "text": text,
                                })

                        elif msg_type == "result":
                            # 最終結果，也可能帶 session_id
                            for key in ("session_id", "sessionId", "conversationId"):
                                if key in data and data[key]:
                                    claude_session_id = str(data[key])
                            result_text = data.get("result", "")
                            if result_text and not full_response:
                                full_response.append(result_text)
                                await websocket.send_json({
                                    "type": "content",
                                    "text": result_text,
                                })

                    except json.JSONDecodeError:
                        if line:
                            full_response.append(line)
                            await websocket.send_json({
                                "type": "delta",
                                "text": line + "\n",
                            })

        # 設定超時
        try:
            await asyncio.wait_for(read_stream(), timeout=CLAUDE_TIMEOUT)
        except asyncio.TimeoutError:
            process.kill()
            timeout_msg = f"⏰ 超時（{CLAUDE_TIMEOUT}秒）"
            await websocket.send_json({"type": "error", "text": timeout_msg})
            return timeout_msg, claude_session_id

        await process.wait()

        # 讀取 stderr
        stderr = await process.stderr.read()
        stderr_text = stderr.decode("utf-8", errors="replace").strip()

        result = "".join(full_response).strip()

        if not result and stderr_text:
            result = f"⚠️ {stderr_text}"
            await websocket.send_json({"type": "error", "text": result})

        if not result:
            result = "（無回應）"
            await websocket.send_json({"type": "content", "text": result})

        return result, claude_session_id

    except FileNotFoundError:
        error_msg = f"❌ 找不到 Claude CLI：{CLAUDE_CLI}"
        await websocket.send_json({"type": "error", "text": error_msg})
        return error_msg, None
    except Exception as e:
        error_msg = f"❌ 執行錯誤：{e}"
        logger.exception("Claude CLI error")
        await websocket.send_json({"type": "error", "text": error_msg})
        return error_msg, None


def _extract_text_from_content(content: dict) -> str:
    """從 Claude 的 content 結構中提取文字。"""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if "text" in content:
            return content["text"]
        if "content" in content:
            parts = content["content"]
            if isinstance(parts, list):
                return "".join(
                    part.get("text", "") if isinstance(part, dict) else str(part)
                    for part in parts
                )
            return str(parts)
    return str(content)


# ══════════════════════════════════════════════════════════════
#  WebSocket Handler
# ══════════════════════════════════════════════════════════════

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """處理 WebSocket 連線（含認證檢查）。"""
    # 必須先 accept，才能正確發送 close code
    await websocket.accept()

    # 從 cookie 驗證身份
    token = websocket.cookies.get("auth_token")
    if not _validate_token(token):
        terminal_log_status(f"🔒 WebSocket 認證失敗: {websocket.client.host}")
        await websocket.close(code=4001, reason="未認證")
        return
    client_ip = websocket.client.host
    terminal_log_status(f"🔗 WebSocket 連線: {client_ip}")

    try:
        while True:
            data = await websocket.receive_json()
            message = data.get("message", "").strip()
            session_id = data.get("session_id", "")

            if not message or not session_id:
                continue

            # 確認 session 存在
            session = await db_get_session(session_id)
            if not session:
                await websocket.send_json({
                    "type": "error",
                    "text": "Session 不存在",
                })
                continue

            terminal_log_user(message)

            # 儲存使用者訊息
            await db_add_message(session_id, "user", message)

            # 如果是第一則訊息，自動命名 session
            msg_count = await db_count_messages(session_id)
            if msg_count == 1:
                new_name = await db_auto_name_session(session_id, message)
                await websocket.send_json({
                    "type": "session_renamed",
                    "session_id": session_id,
                    "name": new_name,
                })

            # ── ! 前綴：直接執行 shell 命令 ──
            if message.startswith("!"):
                cmd_line = message[1:].strip()
                if not cmd_line:
                    continue

                terminal_log_status(f"⚡ Direct command: {cmd_line}")

                if not _is_command_allowed(cmd_line):
                    try:
                        base = shlex.split(cmd_line)[0]
                    except ValueError:
                        base = cmd_line.split()[0]
                    error_msg = (
                        f"⛔ 命令不在白名單中: {base}\n"
                        f"允許的命令: {', '.join(sorted(ALLOWED_COMMANDS))}"
                    )
                    await websocket.send_json({
                        "type": "cmd_output", "text": error_msg,
                    })
                    await websocket.send_json({
                        "type": "cmd_done", "exit_code": 1,
                    })
                    await db_add_message(session_id, "system", error_msg)
                    await websocket.send_json({
                        "type": "done", "session_id": session_id,
                    })
                    continue

                await websocket.send_json({
                    "type": "cmd_start", "command": cmd_line,
                })
                result, exit_code = await run_shell_command(
                    cmd_line, websocket,
                )
                await db_add_message(
                    session_id, "system", f"$ {cmd_line}\n{result}",
                )
                await websocket.send_json({
                    "type": "done", "session_id": session_id,
                })
                continue

            # ── 自然語言：送給 Claude Code CLI ──
            # 通知前端開始處理
            await websocket.send_json({"type": "start"})

            # 呼叫 Claude Code CLI
            response, new_claude_session_id = await run_claude_streaming(
                message, websocket, session_id
            )

            # 儲存 Claude 回應
            await db_add_message(session_id, "assistant", response)

            # 更新 Claude session ID（用於下次 --resume）
            if new_claude_session_id:
                await db_update_claude_session_id(session_id, new_claude_session_id)

            terminal_log_claude(response)

            # 通知前端完成
            await websocket.send_json({
                "type": "done",
                "session_id": session_id,
            })

    except WebSocketDisconnect:
        terminal_log_status(f"📴 WebSocket 斷線: {client_ip}")
    except Exception as e:
        terminal_log_status(f"❌ WebSocket 錯誤: {e}")


# ══════════════════════════════════════════════════════════════
#  Interactive Terminal (PTY + xterm.js)
# ══════════════════════════════════════════════════════════════

def _set_pty_size(fd: int, rows: int, cols: int) -> None:
    """Set the PTY terminal size.

    Args:
        fd: PTY master file descriptor.
        rows: Number of rows.
        cols: Number of columns.
    """
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


@app.websocket("/ws/terminal")
async def terminal_endpoint(websocket: WebSocket):
    """Interactive terminal via PTY + xterm.js."""
    await websocket.accept()

    # Cookie 認證
    token = websocket.cookies.get("auth_token")
    if not _validate_token(token):
        terminal_log_status(
            f"🔒 Terminal auth failed: {websocket.client.host}"
        )
        await websocket.close(code=4001, reason="未認證")
        return

    client_ip = websocket.client.host
    terminal_log_status(f"🖥️  Terminal connected: {client_ip}")

    # 建立 PTY
    master_fd, slave_fd = pty.openpty()

    shell_env = os.environ.copy()
    shell_env["TERM"] = "xterm-256color"
    shell_env["PATH"] = (
        "/opt/homebrew/bin:/usr/local/bin:" + shell_env.get("PATH", "")
    )

    proc = subprocess.Popen(
        [SHELL_PATH, "-l"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=os.setsid,
        env=shell_env,
        cwd=CLAUDE_WORKDIR,
    )
    os.close(slave_fd)

    # 設定 non-blocking
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    output_queue: asyncio.Queue[bytes] = asyncio.Queue()
    loop = asyncio.get_event_loop()

    def _on_pty_read() -> None:
        """Callback when PTY has data to read."""
        try:
            data = os.read(master_fd, 65536)
            if data:
                output_queue.put_nowait(data)
        except (OSError, BlockingIOError):
            pass

    loop.add_reader(master_fd, _on_pty_read)

    async def _send_pty_output() -> None:
        """Forward PTY output to WebSocket."""
        try:
            while True:
                data = await output_queue.get()
                await websocket.send_bytes(data)
        except Exception:
            pass

    send_task = asyncio.create_task(_send_pty_output())

    try:
        while True:
            msg = await websocket.receive()
            msg_type = msg.get("type", "")

            if msg_type == "websocket.receive":
                if "bytes" in msg and msg["bytes"]:
                    os.write(master_fd, msg["bytes"])
                elif "text" in msg and msg["text"]:
                    try:
                        data = json.loads(msg["text"])
                        if data.get("type") == "resize":
                            _set_pty_size(
                                master_fd,
                                data.get("rows", 24),
                                data.get("cols", 80),
                            )
                        elif data.get("type") == "input":
                            os.write(
                                master_fd,
                                data["data"].encode("utf-8"),
                            )
                    except (json.JSONDecodeError, KeyError):
                        pass
            elif msg_type == "websocket.disconnect":
                break

    except WebSocketDisconnect:
        pass
    except Exception as e:
        terminal_log_status(f"❌ Terminal error: {e}")
    finally:
        loop.remove_reader(master_fd)
        send_task.cancel()
        try:
            os.kill(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        terminal_log_status(f"🖥️  Terminal disconnected: {client_ip}")


# ══════════════════════════════════════════════════════════════
#  啟動
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn

    print(f"""
{BOLD}╔══════════════════════════════════════════╗
║     Claude Web Chat Bridge               ║
║     🔒 Password Protected                ║
╠══════════════════════════════════════════╣
║  📱 手機打開: http://{HOST}:{PORT}       ║
║  📂 工作目錄: {CLAUDE_WORKDIR:<25s}║
║  🤖 Claude:   {CLAUDE_CLI:<25s}║
╚══════════════════════════════════════════╝{RESET}
""", flush=True)

    uvicorn.run(
        "server:app",
        host=HOST,
        port=PORT,
        log_level="info",
    )
