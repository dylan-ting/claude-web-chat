#!/bin/bash
# Claude Web Chat Bridge — Cross-platform Setup
# Supports macOS (LaunchAgent) and Linux (systemd)
#
# Usage:
#   git clone <repo>
#   cd claude-web-chat
#   bash setup.sh

set -e

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'
BOLD='\033[1m'
DIM='\033[2m'

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

OS="$(uname -s)"  # Darwin or Linux
ARCH="$(uname -m)"

echo -e "\n${BOLD}${BLUE}══════════════════════════════════════${NC}"
echo -e "${BOLD}${BLUE}  Claude Web Chat Bridge — Setup${NC}"
echo -e "${BOLD}${BLUE}  OS: ${OS} (${ARCH})${NC}"
echo -e "${BOLD}${BLUE}══════════════════════════════════════${NC}\n"

TOTAL_STEPS=9

# ── Helper: auto-detect Claude CLI ────────────────────────
find_claude_cli() {
    for path in \
        /opt/homebrew/bin/claude \
        /usr/local/bin/claude \
        "$HOME/.npm-global/bin/claude" \
        "$HOME/.local/bin/claude" \
        "$HOME/.nvm/versions/node/*/bin/claude"; do
        if [ -x "$path" ]; then
            echo "$path"
            return
        fi
    done
    which claude 2>/dev/null || echo ""
}

# ── Helper: auto-detect local IP ─────────────────────────
get_local_ip() {
    if [ "$OS" = "Darwin" ]; then
        ifconfig en0 2>/dev/null | grep 'inet ' | awk '{print $2}'
    else
        ip -4 addr show scope global 2>/dev/null | grep 'inet ' | head -1 | awk '{print $2}' | cut -d/ -f1
    fi
}

# ── Helper: check if we can use sudo ─────────────────────
can_sudo() {
    # 如果是 root 就不需要 sudo
    if [ "$(id -u)" -eq 0 ]; then
        return 0
    fi
    # 檢查 sudo 是否可用
    if command -v sudo &>/dev/null; then
        return 0
    fi
    return 1
}

# ── Helper: run with sudo if needed ──────────────────────
run_privileged() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo &>/dev/null; then
        sudo "$@"
    else
        echo -e "  ${RED}❌ 需要 root 權限但 sudo 不可用${NC}"
        return 1
    fi
}

# ── Helper: detect user's home dir ───────────────────────
USER_HOME="$HOME"

# ══════════════════════════════════════════════════════════
# Step 0: 安裝系統依賴（Linux）
# ══════════════════════════════════════════════════════════
if [ "$OS" = "Linux" ]; then
    echo -e "${BLUE}[0/${TOTAL_STEPS}] 檢查系統依賴（Linux）${NC}"
    NEED_APT_UPDATE=false
    PKGS_TO_INSTALL=""

    # 檢查 python3-venv
    if ! python3 -m venv --help &>/dev/null 2>&1; then
        PY_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "3")
        PKGS_TO_INSTALL="python${PY_VER}-venv"
        NEED_APT_UPDATE=true
    fi

    # 檢查 Node.js / npm（Claude CLI 需要）
    if ! command -v npm &>/dev/null && ! command -v node &>/dev/null; then
        PKGS_TO_INSTALL="$PKGS_TO_INSTALL nodejs npm"
        NEED_APT_UPDATE=true
    fi

    if [ -n "$PKGS_TO_INSTALL" ]; then
        echo -e "  ${YELLOW}需要安裝: ${PKGS_TO_INSTALL}${NC}"
        if can_sudo; then
            if [ "$NEED_APT_UPDATE" = true ]; then
                run_privileged apt-get update -qq
            fi
            run_privileged apt-get install -y -qq $PKGS_TO_INSTALL
            echo -e "  ${GREEN}✅ 系統依賴安裝完成${NC}"
        else
            echo -e "  ${RED}❌ 無法自動安裝，請手動執行:${NC}"
            echo -e "     ${YELLOW}sudo apt-get install -y ${PKGS_TO_INSTALL}${NC}"
            exit 1
        fi
    else
        echo -e "  ${GREEN}✅ 系統依賴已齊全${NC}"
    fi
    echo ""
fi

# ══════════════════════════════════════════════════════════
# Step 1: Auto-detect / install Claude CLI
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[1/${TOTAL_STEPS}] 偵測 / 安裝 Claude Code CLI${NC}"
CLAUDE_CLI_PATH=$(find_claude_cli)

if [ -n "$CLAUDE_CLI_PATH" ]; then
    CLAUDE_VER=$("$CLAUDE_CLI_PATH" --version 2>/dev/null || echo "")
    echo -e "  ${GREEN}✅ 找到: ${CLAUDE_CLI_PATH} (${CLAUDE_VER})${NC}"
else
    echo -e "  ${YELLOW}⚠️ 找不到 Claude CLI，嘗試自動安裝...${NC}"

    if command -v npm &>/dev/null; then
        # 先嘗試普通安裝，失敗則用 sudo
        echo -e "  ${DIM}npm install -g @anthropic-ai/claude-code${NC}"
        if npm install -g @anthropic-ai/claude-code 2>&1 | tail -3; then
            CLAUDE_CLI_PATH=$(find_claude_cli)
        fi

        # 如果普通安裝失敗，用 sudo 重試
        if [ -z "$CLAUDE_CLI_PATH" ] && can_sudo; then
            echo -e "  ${YELLOW}⚠️ 權限不足，使用 sudo 重試...${NC}"
            run_privileged npm install -g @anthropic-ai/claude-code 2>&1 | tail -3
            CLAUDE_CLI_PATH=$(find_claude_cli)
        fi

        if [ -n "$CLAUDE_CLI_PATH" ]; then
            CLAUDE_VER=$("$CLAUDE_CLI_PATH" --version 2>/dev/null || echo "")
            echo -e "  ${GREEN}✅ 安裝成功: ${CLAUDE_CLI_PATH} (${CLAUDE_VER})${NC}"
        else
            echo -e "  ${RED}❌ Claude CLI 安裝失敗，請手動安裝:${NC}"
            echo -e "     ${YELLOW}sudo npm install -g @anthropic-ai/claude-code${NC}"
            CLAUDE_CLI_PATH="/usr/local/bin/claude"
        fi
    else
        echo -e "  ${RED}❌ 找不到 npm，無法自動安裝 Claude CLI${NC}"
        echo -e "     請先安裝 Node.js: ${YELLOW}https://nodejs.org/${NC}"
        echo -e "     然後執行: ${YELLOW}sudo npm install -g @anthropic-ai/claude-code${NC}"
        CLAUDE_CLI_PATH="/usr/local/bin/claude"
    fi
fi

# ══════════════════════════════════════════════════════════
# Step 2: 檢查 / 互動設定 ANTHROPIC_API_KEY
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[2/${TOTAL_STEPS}] 檢查 ANTHROPIC_API_KEY${NC}"

HAS_API_KEY=false
# 檢查環境變數
if [ -n "$ANTHROPIC_API_KEY" ]; then
    HAS_API_KEY=true
fi
# 檢查 shell rc 檔案
SHELL_RC="$USER_HOME/.bashrc"
if [ -n "$ZSH_VERSION" ] || [ "$SHELL" = "/bin/zsh" ]; then
    SHELL_RC="$USER_HOME/.zshrc"
fi
for rc in "$USER_HOME/.zshrc" "$USER_HOME/.bashrc" "$USER_HOME/.profile"; do
    if [ -f "$rc" ] && grep -q "ANTHROPIC_API_KEY" "$rc" 2>/dev/null; then
        HAS_API_KEY=true
        break
    fi
done

if [ "$HAS_API_KEY" = true ]; then
    echo -e "  ${GREEN}✅ ANTHROPIC_API_KEY 已設定${NC}"
else
    echo -e "  ${YELLOW}⚠️ ANTHROPIC_API_KEY 尚未設定${NC}"
    echo -e "  ${DIM}Claude Code 需要 API Key 才能運作。${NC}"
    echo -e "  ${DIM}從 https://console.anthropic.com/settings/keys 取得${NC}"
    echo ""
    read -rp "  請輸入 ANTHROPIC_API_KEY（直接 Enter 跳過，稍後再設定）: " INPUT_KEY
    if [ -n "$INPUT_KEY" ]; then
        echo "export ANTHROPIC_API_KEY=${INPUT_KEY}" >> "$SHELL_RC"
        export ANTHROPIC_API_KEY="$INPUT_KEY"
        HAS_API_KEY=true
        echo -e "  ${GREEN}✅ 已寫入 ${SHELL_RC}${NC}"
    else
        echo -e "  ${YELLOW}⏭️ 跳過，稍後請手動設定:${NC}"
        echo -e "  ${YELLOW}echo 'export ANTHROPIC_API_KEY=sk-ant-...' >> ${SHELL_RC}${NC}"
    fi
fi

# ══════════════════════════════════════════════════════════
# Step 3: 建立 .env
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[3/${TOTAL_STEPS}] 建立 .env 設定${NC}"
if [ ! -f .env ]; then
    GENERATED_PW=$(openssl rand -base64 12 | tr -d '=/+' | head -c 12)
    cat > .env << EOF
# Claude Web Chat Bridge 設定
CLAUDE_CLI=${CLAUDE_CLI_PATH}
CLAUDE_WORKDIR=${DIR%/*}
CLAUDE_TIMEOUT=300
HOST=0.0.0.0
PORT=8080

# 🔒 登入密碼（自動產生，可自行修改）
AUTH_PASSWORD=${GENERATED_PW}

# Token 有效期（小時），預設 7 天
TOKEN_EXPIRY_HOURS=168

# Shell 命令白名單（逗號分隔）
# ALLOWED_COMMANDS=ls,cat,head,tail,grep,find,ssh,git,docker,sqaci

# Shell 路徑（預設用 \$SHELL 環境變數）
# SHELL_PATH=/bin/bash

# 命令超時（秒）
# CMD_TIMEOUT=60
EOF
    echo -e "  ${GREEN}✅ .env 已建立${NC}"
    echo -e "  ${YELLOW}🔑 自動產生的密碼: ${BOLD}${GENERATED_PW}${NC}"
    echo -e "  ${DIM}   （請記住此密碼，或編輯 .env 修改）${NC}"
else
    # 確保 .env 有 AUTH_PASSWORD
    if ! grep -q "^AUTH_PASSWORD=" .env; then
        GENERATED_PW=$(openssl rand -base64 12 | tr -d '=/+' | head -c 12)
        echo "" >> .env
        echo "# 🔒 登入密碼" >> .env
        echo "AUTH_PASSWORD=${GENERATED_PW}" >> .env
        echo -e "  ${YELLOW}⚠️ 已追加 AUTH_PASSWORD${NC}"
        echo -e "  ${YELLOW}🔑 密碼: ${BOLD}${GENERATED_PW}${NC}"
    fi
    # 更新 Claude CLI 路徑（如果還是舊的路徑但不存在）
    EXISTING_CLI=$(grep "^CLAUDE_CLI=" .env | cut -d= -f2-)
    if [ -n "$EXISTING_CLI" ] && [ ! -x "$EXISTING_CLI" ] && [ -n "$CLAUDE_CLI_PATH" ]; then
        sed -i.bak "s|^CLAUDE_CLI=.*|CLAUDE_CLI=${CLAUDE_CLI_PATH}|" .env && rm -f .env.bak
        echo -e "  ${YELLOW}⚠️ 已更新 CLAUDE_CLI 路徑: ${CLAUDE_CLI_PATH}${NC}"
    fi
    echo -e "  ${YELLOW}⚠️ .env 已存在，跳過建立${NC}"
fi

AUTH_PW=$(grep "^AUTH_PASSWORD=" .env | cut -d= -f2-)

# ══════════════════════════════════════════════════════════
# Step 4: 建立 Python venv + 安裝依賴
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[4/${TOTAL_STEPS}] 建立 Python 虛擬環境 + 安裝依賴${NC}"
if [ ! -d .venv ]; then
    python3 -m venv .venv
    echo -e "  ${GREEN}✅ .venv 已建立${NC}"
else
    echo -e "  ${YELLOW}⚠️ .venv 已存在，跳過建立${NC}"
fi

source .venv/bin/activate
pip install -q -r requirements.txt
echo -e "  ${GREEN}✅ 依賴安裝完成${NC}"

# ══════════════════════════════════════════════════════════
# Step 5: 建立 data 目錄
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[5/${TOTAL_STEPS}] 建立資料目錄${NC}"
mkdir -p data
echo -e "  ${GREEN}✅ data/ 目錄已建立${NC}"

# ══════════════════════════════════════════════════════════
# Step 6: 設定 MCP（~/.claude.json）
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[6/${TOTAL_STEPS}] 設定 Claude Code MCP Server${NC}"

CLAUDE_JSON="$USER_HOME/.claude.json"
MCP_SERVER_PATH="${DIR}/mcp-servers/jira-query/mcp_server.py"
VENV_PYTHON="${DIR}/.venv/bin/python"

# 用 Python 安全修改 JSON（不需要 jq）
python3 << PYEOF
import json
import os

claude_json_path = "${CLAUDE_JSON}"
venv_python = "${VENV_PYTHON}"
mcp_server_path = "${MCP_SERVER_PATH}"

# 讀取或建立 ~/.claude.json
if os.path.exists(claude_json_path):
    with open(claude_json_path, "r") as f:
        try:
            config = json.load(f)
        except json.JSONDecodeError:
            config = {}
else:
    config = {}

# 確保 mcpServers 存在
if "mcpServers" not in config:
    config["mcpServers"] = {}

# 檢查是否需要更新
current = config["mcpServers"].get("jira-query", {})
need_update = (
    current.get("command") != venv_python
    or current.get("args") != [mcp_server_path]
)

if need_update:
    config["mcpServers"]["jira-query"] = {
        "type": "stdio",
        "command": venv_python,
        "args": [mcp_server_path],
        "env": {}
    }
    with open(claude_json_path, "w") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
    print("  UPDATED")
else:
    print("  SKIP")
PYEOF

MCP_RESULT=$(python3 -c "
import json, os
p = '${CLAUDE_JSON}'
if os.path.exists(p):
    c = json.load(open(p))
    jq = c.get('mcpServers', {}).get('jira-query', {})
    if jq.get('command') == '${VENV_PYTHON}':
        print('OK')
    else:
        print('MISMATCH')
else:
    print('MISSING')
" 2>/dev/null || echo "ERROR")

if [ "$MCP_RESULT" = "OK" ]; then
    echo -e "  ${GREEN}✅ jira-query MCP 已設定到 ~/.claude.json${NC}"
else
    echo -e "  ${YELLOW}⚠️ MCP 設定可能有問題，請手動檢查 ~/.claude.json${NC}"
fi

# ══════════════════════════════════════════════════════════
# Step 7: 設定 Jira 帳密
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[7/${TOTAL_STEPS}] 設定 Jira MCP 帳密${NC}"

JIRA_ENV="${DIR}/mcp-servers/jira-query/.env"
JIRA_ENV_EXAMPLE="${DIR}/mcp-servers/jira-query/env.example"

if [ -f "$JIRA_ENV" ]; then
    # 檢查是否有填入實際值
    if grep -q "your-api-token-here" "$JIRA_ENV" 2>/dev/null; then
        echo -e "  ${YELLOW}⚠️ Jira .env 存在但尚未填入帳密${NC}"
        echo -e "  ${DIM}   請編輯: ${JIRA_ENV}${NC}"
    else
        echo -e "  ${GREEN}✅ Jira .env 已設定${NC}"
    fi
elif [ -f "$JIRA_ENV_EXAMPLE" ]; then
    cp "$JIRA_ENV_EXAMPLE" "$JIRA_ENV"
    echo -e "  ${YELLOW}⚠️ 已從 env.example 建立 Jira .env${NC}"
    echo -e "  ${RED}❗ 請編輯以下檔案，填入你的 Jira 帳密:${NC}"
    echo -e "     ${BOLD}${JIRA_ENV}${NC}"
    echo -e ""
    echo -e "  ${DIM}   需要的資訊:${NC}"
    echo -e "  ${DIM}   - JIRA_BASE_URL (例如 https://ubiquiti.atlassian.net)${NC}"
    echo -e "  ${DIM}   - JIRA_EMAIL    (你的 Jira 登入 email)${NC}"
    echo -e "  ${DIM}   - JIRA_API_TOKEN (從 Atlassian 產生)${NC}"
else
    echo -e "  ${YELLOW}⚠️ 找不到 env.example，建立預設 Jira .env${NC}"
    cat > "$JIRA_ENV" << 'JIRAEOF'
# Jira 連線設定
JIRA_BASE_URL=https://ubiquiti.atlassian.net
JIRA_EMAIL=your.name@ui.com
JIRA_API_TOKEN=your-api-token-here
JIRAEOF
    echo -e "  ${RED}❗ 請編輯: ${JIRA_ENV}${NC}"
fi

# ══════════════════════════════════════════════════════════
# Step 8: 驗證 Claude CLI
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[8/${TOTAL_STEPS}] 驗證 Claude Code CLI${NC}"
ACTUAL_CLI=$(grep "^CLAUDE_CLI=" .env | cut -d= -f2-)
if [ -n "$ACTUAL_CLI" ]; then
    CLAUDE_VER=$("$ACTUAL_CLI" --version 2>/dev/null || echo "")
else
    CLAUDE_VER=""
fi
if [ -n "$CLAUDE_VER" ]; then
    echo -e "  ${GREEN}✅ Claude Code: ${CLAUDE_VER}${NC}"
else
    echo -e "  ${RED}❌ 找不到 Claude CLI，請確認已安裝${NC}"
    echo -e "     安裝: ${YELLOW}sudo npm install -g @anthropic-ai/claude-code${NC}"
fi

# ══════════════════════════════════════════════════════════
# Step 9: 建立系統服務
# ══════════════════════════════════════════════════════════
echo -e "${BLUE}[9/${TOTAL_STEPS}] 建立系統服務（開機自啟動）${NC}"

if [ "$OS" = "Darwin" ]; then
    # ── macOS: LaunchAgent ──
    PLIST="$USER_HOME/Library/LaunchAgents/com.claude-web-chat.plist"
    mkdir -p "$USER_HOME/Library/LaunchAgents"
    cat > "$PLIST" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.claude-web-chat</string>
    <key>ProgramArguments</key>
    <array>
        <string>${DIR}/.venv/bin/python</string>
        <string>${DIR}/server.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${DIR}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/claude-web-chat.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/claude-web-chat.err</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>HOME</key>
        <string>${USER_HOME}</string>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>
</dict>
</plist>
EOF
    echo -e "  ${GREEN}✅ LaunchAgent 已建立${NC}"

    # 載入服務
    launchctl unload "$PLIST" 2>/dev/null || true
    sleep 1
    launchctl load "$PLIST"
    sleep 3

    SERVICE_CMD_RESTART="launchctl unload $PLIST && launchctl load $PLIST"
    SERVICE_CMD_STOP="launchctl unload $PLIST"

elif [ "$OS" = "Linux" ]; then
    # ── Linux: systemd user service ──
    SVCDIR="$USER_HOME/.config/systemd/user"
    SVCFILE="$SVCDIR/claude-web-chat.service"
    mkdir -p "$SVCDIR"
    cat > "$SVCFILE" << EOF
[Unit]
Description=Claude Web Chat Bridge
After=network.target

[Service]
Type=simple
ExecStart=${DIR}/.venv/bin/python ${DIR}/server.py
WorkingDirectory=${DIR}
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=PATH=/usr/local/bin:/usr/bin:/bin
Environment=HOME=${USER_HOME}
StandardOutput=append:/tmp/claude-web-chat.log
StandardError=append:/tmp/claude-web-chat.err

[Install]
WantedBy=default.target
EOF
    echo -e "  ${GREEN}✅ systemd user service 已建立${NC}"

    # 確保 user service 在登出後仍可運行
    if command -v loginctl &>/dev/null; then
        loginctl enable-linger "$(whoami)" 2>/dev/null || true
        echo -e "  ${GREEN}✅ loginctl enable-linger (service 不會因 SSH 登出而停止)${NC}"
    fi

    # 啟動服務
    systemctl --user daemon-reload
    systemctl --user enable claude-web-chat.service
    systemctl --user restart claude-web-chat.service
    sleep 3

    SERVICE_CMD_RESTART="systemctl --user restart claude-web-chat"
    SERVICE_CMD_STOP="systemctl --user stop claude-web-chat"

else
    echo -e "  ${YELLOW}⚠️ 不支援的 OS ($OS)，請手動啟動:${NC}"
    echo -e "     cd $DIR && .venv/bin/python server.py"
    SERVICE_CMD_RESTART="cd $DIR && .venv/bin/python server.py"
    SERVICE_CMD_STOP="pkill -f claude-web-chat/server.py"
fi

# ══════════════════════════════════════════════════════════
# 完成！
# ══════════════════════════════════════════════════════════
echo ""
PID=$(pgrep -f "claude-web-chat/server.py" 2>/dev/null || echo "")
LOCAL_IP=$(get_local_ip)

if [ -n "$PID" ]; then
    echo -e "${GREEN}${BOLD}══════════════════════════════════════${NC}"
    echo -e "${GREEN}${BOLD}  🎉 啟動成功！${NC}"
    echo -e "${GREEN}${BOLD}══════════════════════════════════════${NC}"
    echo ""
    echo -e "  📱 手機打開: ${BOLD}http://${LOCAL_IP:-10.x.x.x}:8080${NC}"
    echo -e "  💻 電腦打開: ${BOLD}http://localhost:8080${NC}"
    echo -e "  🔑 登入密碼: ${BOLD}${AUTH_PW}${NC}"
    echo ""
    echo -e "  ${DIM}查看 log:  tail -f /tmp/claude-web-chat.log${NC}"
    echo -e "  ${DIM}重啟服務:  ${SERVICE_CMD_RESTART}${NC}"
    echo -e "  ${DIM}停止服務:  ${SERVICE_CMD_STOP}${NC}"
else
    echo -e "${RED}❌ 服務啟動失敗，查看 log：${NC}"
    echo -e "   cat /tmp/claude-web-chat.err"
    echo ""
    tail -20 /tmp/claude-web-chat.err 2>/dev/null || echo "(no error log found)"
fi

# 提醒待辦事項
echo ""
echo -e "${BOLD}📋 部署後待辦:${NC}"
TODOS=0

if [ "$HAS_API_KEY" != true ]; then
    TODOS=$((TODOS + 1))
    echo -e "  ${TODOS}. ${YELLOW}設定 ANTHROPIC_API_KEY（Claude Code 需要）${NC}"
fi

if [ -f "$JIRA_ENV" ] && grep -q "your-api-token-here" "$JIRA_ENV" 2>/dev/null; then
    TODOS=$((TODOS + 1))
    echo -e "  ${TODOS}. ${YELLOW}編輯 Jira 帳密: ${JIRA_ENV}${NC}"
fi

if [ "$TODOS" -eq 0 ]; then
    echo -e "  ${GREEN}✅ 全部設定完成，沒有待辦事項！${NC}"
fi

echo ""
