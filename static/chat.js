/**
 * Claude Web Chat — Client
 *
 * 認證 + Session 管理 + WebSocket + Markdown 渲染 + 串流顯示
 */

// ══════════════════════════════════════════════════════════
//  DOM Elements
// ══════════════════════════════════════════════════════════

const loginOverlay = document.getElementById('login-overlay');
const loginForm = document.getElementById('login-form');
const loginPassword = document.getElementById('login-password');
const loginError = document.getElementById('login-error');
const loginBtn = document.getElementById('login-btn');

const appEl = document.getElementById('app');
const sidebar = document.getElementById('sidebar');
const sidebarBackdrop = document.getElementById('sidebar-backdrop');
const menuBtn = document.getElementById('menu-btn');
const sessionListEl = document.getElementById('session-list');
const newSessionBtn = document.getElementById('new-session-btn');
const logoutBtn = document.getElementById('logout-btn');

const messagesEl = document.getElementById('messages');
const chatContainer = document.getElementById('chat-container');
const inputEl = document.getElementById('input');
const sendBtn = document.getElementById('send-btn');
const statusEl = document.getElementById('status');

// Tab & Terminal elements
const tabBtns = document.querySelectorAll('.tab-btn');
const chatPanel = document.getElementById('chat-panel');
const terminalPanel = document.getElementById('terminal-panel');
const terminalContainer = document.getElementById('terminal-container');

// ══════════════════════════════════════════════════════════
//  State
// ══════════════════════════════════════════════════════════

let ws = null;
let isProcessing = false;
let currentClaudeBubble = null;
let currentClaudeText = '';
let reconnectDelay = 1000;
let currentSessionId = null;
let sessions = [];

// Terminal state
let activeTab = 'chat';
let term = null;
let termWs = null;
let fitAddon = null;
let currentCmdBlock = null;
let currentCmdText = '';

// ══════════════════════════════════════════════════════════
//  Markdown Config
// ══════════════════════════════════════════════════════════

if (typeof marked !== 'undefined') {
    marked.setOptions({
        breaks: true,
        gfm: true,
        highlight: function (code, lang) {
            if (typeof hljs !== 'undefined' && lang && hljs.getLanguage(lang)) {
                try {
                    return hljs.highlight(code, { language: lang }).value;
                } catch (_) { /* ignore */ }
            }
            return code;
        },
    });
}

// ══════════════════════════════════════════════════════════
//  Auth
// ══════════════════════════════════════════════════════════

async function checkAuth() {
    console.log('[Auth] Checking auth...');
    try {
        const res = await fetch('/api/auth/check');
        const data = await res.json();
        console.log('[Auth] Check result:', data);
        if (data.authenticated) {
            await showApp();
        } else {
            showLogin();
        }
    } catch (e) {
        console.error('[Auth] Check failed:', e);
        showLogin();
    }
}

function showLogin() {
    console.log('[Auth] Showing login page');
    loginOverlay.hidden = false;
    appEl.hidden = true;
    loginPassword.value = '';
    loginPassword.focus();
}

async function showApp() {
    console.log('[Auth] Showing app');
    loginOverlay.hidden = true;
    appEl.hidden = false;
    try {
        await loadSessions();
    } catch (e) {
        console.error('[Auth] loadSessions error:', e);
    }
    connectWS();
}

loginForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const password = loginPassword.value;
    if (!password) return;

    loginBtn.disabled = true;
    loginBtn.textContent = '登入中...';
    loginError.hidden = true;

    try {
        console.log('[Auth] Logging in...');
        const res = await fetch('/api/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ password }),
        });
        console.log('[Auth] Login response status:', res.status);
        if (res.ok) {
            await showApp();
        } else {
            let detail = '登入失敗';
            try {
                const data = await res.json();
                detail = data.detail || detail;
            } catch (_) { /* non-JSON response */ }
            loginError.textContent = detail;
            loginError.hidden = false;
            loginPassword.value = '';
            loginPassword.focus();
        }
    } catch (err) {
        console.error('[Auth] Login error:', err);
        loginError.textContent = '連線失敗';
        loginError.hidden = false;
    }

    loginBtn.disabled = false;
    loginBtn.textContent = '登入';
});

logoutBtn.addEventListener('click', async () => {
    try {
        await fetch('/api/logout', { method: 'POST' });
    } catch (_) { /* ignore */ }
    if (ws) {
        ws.close();
        ws = null;
    }
    currentSessionId = null;
    sessions = [];
    showLogin();
});

// ══════════════════════════════════════════════════════════
//  Session Management
// ══════════════════════════════════════════════════════════

async function loadSessions() {
    try {
        const res = await fetch('/api/sessions');
        if (res.status === 401) {
            showLogin();
            return;
        }
        sessions = await res.json();
        renderSessionList();

        if (sessions.length === 0) {
            await createNewSession();
        } else if (!currentSessionId || !sessions.find(s => s.id === currentSessionId)) {
            await switchSession(sessions[0].id);
        }
    } catch (e) {
        console.error('Failed to load sessions:', e);
    }
}

function renderSessionList() {
    sessionListEl.innerHTML = '';

    if (sessions.length === 0) {
        sessionListEl.innerHTML = '<div class="session-list-empty">尚無對話</div>';
        return;
    }

    sessions.forEach(session => {
        const item = document.createElement('div');
        item.className = `session-item${session.id === currentSessionId ? ' active' : ''}`;
        item.dataset.id = session.id;

        const nameSpan = document.createElement('span');
        nameSpan.className = 'session-name';
        nameSpan.textContent = session.name;
        item.appendChild(nameSpan);

        const delBtn = document.createElement('button');
        delBtn.className = 'session-delete';
        delBtn.textContent = '×';
        delBtn.title = '刪除';
        item.appendChild(delBtn);

        // Click to switch
        item.addEventListener('click', (e) => {
            if (e.target.closest('.session-delete')) return;
            switchSession(session.id);
            closeSidebar();
        });

        // Delete
        delBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (sessions.length <= 1) {
                // Don't delete the last session, just clear it
                return;
            }
            await deleteSession(session.id);
        });

        sessionListEl.appendChild(item);
    });
}

async function createNewSession() {
    try {
        const res = await fetch('/api/sessions', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: '新對話' }),
        });
        const session = await res.json();
        sessions.unshift(session);
        await switchSession(session.id);
        renderSessionList();
        closeSidebar();
    } catch (e) {
        console.error('Failed to create session:', e);
    }
}

async function deleteSession(sessionId) {
    try {
        await fetch(`/api/sessions/${sessionId}`, { method: 'DELETE' });
        sessions = sessions.filter(s => s.id !== sessionId);

        if (currentSessionId === sessionId) {
            currentSessionId = null;
            if (sessions.length > 0) {
                await switchSession(sessions[0].id);
            } else {
                await createNewSession();
                return;
            }
        }
        renderSessionList();
    } catch (e) {
        console.error('Failed to delete session:', e);
    }
}

async function switchSession(sessionId) {
    if (sessionId === currentSessionId) return;
    currentSessionId = sessionId;
    renderSessionList();
    await loadMessages(sessionId);
}

async function loadMessages(sessionId) {
    messagesEl.innerHTML = '';

    try {
        const res = await fetch(`/api/sessions/${sessionId}/messages`);
        if (res.status === 401) {
            showLogin();
            return;
        }
        const messages = await res.json();

        if (messages.length === 0) {
            messagesEl.innerHTML = `
                <div class="system-message">
                    <p>👋 輸入任何指令，Claude Code 會在你的 Mac 上執行。</p>
                    <p class="hint">試試：搜 Jira 上 UDM-Beast 的 bug</p>
                </div>
            `;
        } else {
            messages.forEach(msg => {
                if (msg.role === 'user') {
                    addUserMessage(msg.content);
                } else if (msg.role === 'system') {
                    // Command output: stored as "$ command\noutput"
                    const content = msg.content;
                    if (content.startsWith('$ ')) {
                        const nl = content.indexOf('\n');
                        const command = nl > 0 ? content.substring(2, nl) : content.substring(2);
                        const output = nl > 0 ? content.substring(nl + 1) : '';
                        const block = addCommandBlock(command);
                        updateCommandBlock(block, output);
                        finalizeCommandBlock(block, 0);
                    } else {
                        const bubble = addClaudeMessage('');
                        updateClaudeBubble(bubble, content);
                    }
                } else {
                    const bubble = addClaudeMessage('');
                    updateClaudeBubble(bubble, msg.content);
                }
            });
            highlightCodeBlocks();
            addCopyButtons();
        }

        scrollToBottom();
    } catch (e) {
        console.error('Failed to load messages:', e);
    }
}

// ══════════════════════════════════════════════════════════
//  Sidebar Toggle
// ══════════════════════════════════════════════════════════

function openSidebar() {
    sidebar.classList.add('open');
    sidebarBackdrop.classList.add('visible');
}

function closeSidebar() {
    sidebar.classList.remove('open');
    sidebarBackdrop.classList.remove('visible');
}

menuBtn.addEventListener('click', () => {
    sidebar.classList.contains('open') ? closeSidebar() : openSidebar();
});

sidebarBackdrop.addEventListener('click', closeSidebar);
newSessionBtn.addEventListener('click', createNewSession);

// ══════════════════════════════════════════════════════════
//  Tab Switching (Chat / Terminal)
// ══════════════════════════════════════════════════════════

tabBtns.forEach(btn => {
    btn.addEventListener('click', () => {
        const tab = btn.dataset.tab;
        if (tab === activeTab) return;

        activeTab = tab;

        // Update tab buttons
        tabBtns.forEach(b => b.classList.toggle('active', b.dataset.tab === tab));

        // Switch panels
        chatPanel.classList.toggle('active-panel', tab === 'chat');
        terminalPanel.classList.toggle('active-panel', tab === 'terminal');

        if (tab === 'terminal') {
            initTerminal();
            if (fitAddon) {
                setTimeout(() => fitAddon.fit(), 50);
            }
        } else if (tab === 'chat') {
            scrollToBottom();
        }
    });
});

// ══════════════════════════════════════════════════════════
//  WebSocket
// ══════════════════════════════════════════════════════════

function connectWS() {
    if (ws && ws.readyState <= WebSocket.OPEN) {
        return; // Already connected or connecting
    }

    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${location.host}/ws`;

    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        console.log('[WS] Connected');
        setStatus('已連線', 'connected');
        isProcessing = false;
        sendBtn.disabled = !inputEl.value.trim();
        reconnectDelay = 1000;
    };

    ws.onclose = (e) => {
        console.log('[WS] Closed, code:', e.code, 'reason:', e.reason);
        // Never redirect to login from WS close — only explicit logout does that
        setStatus('已斷線，重新連線中...', 'connecting');
        sendBtn.disabled = true;
        setTimeout(connectWS, reconnectDelay);
        reconnectDelay = Math.min(reconnectDelay * 2, 10000);
    };

    ws.onerror = (e) => {
        console.error('[WS] Error:', e);
        setStatus('連線錯誤', 'error');
    };

    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        handleMessage(data);
    };
}

// ══════════════════════════════════════════════════════════
//  Message Handling
// ══════════════════════════════════════════════════════════

function handleMessage(data) {
    switch (data.type) {
        case 'start':
            setStatus('思考中...', 'thinking');
            isProcessing = true;
            sendBtn.disabled = true;
            currentClaudeText = '';
            currentClaudeBubble = addClaudeMessage('');
            showThinking(currentClaudeBubble);
            break;

        case 'delta':
            hideThinking(currentClaudeBubble);
            currentClaudeText += data.text;
            updateClaudeBubble(currentClaudeBubble, currentClaudeText);
            scrollToBottom();
            break;

        case 'content':
            hideThinking(currentClaudeBubble);
            currentClaudeText = data.text;
            updateClaudeBubble(currentClaudeBubble, currentClaudeText);
            scrollToBottom();
            break;

        case 'error':
            hideThinking(currentClaudeBubble);
            if (currentClaudeBubble) {
                currentClaudeText += data.text;
                updateClaudeBubble(currentClaudeBubble, currentClaudeText);
            } else {
                currentClaudeBubble = addClaudeMessage(data.text);
            }
            scrollToBottom();
            break;

        case 'cmd_start':
            setStatus('執行中...', 'thinking');
            isProcessing = true;
            sendBtn.disabled = true;
            currentCmdText = '';
            currentCmdBlock = addCommandBlock(data.command);
            break;

        case 'cmd_output':
            currentCmdText += data.text;
            updateCommandBlock(currentCmdBlock, currentCmdText);
            scrollToBottom();
            break;

        case 'cmd_done':
            if (currentCmdBlock) {
                finalizeCommandBlock(currentCmdBlock, data.exit_code);
            }
            currentCmdBlock = null;
            currentCmdText = '';
            setStatus('已連線', 'connected');
            isProcessing = false;
            sendBtn.disabled = !inputEl.value.trim();
            scrollToBottom();
            break;

        case 'session_renamed': {
            const idx = sessions.findIndex(s => s.id === data.session_id);
            if (idx !== -1) {
                sessions[idx].name = data.name;
                renderSessionList();
            }
            break;
        }

        case 'done':
            setStatus('已連線', 'connected');
            isProcessing = false;
            sendBtn.disabled = !inputEl.value.trim();
            currentClaudeBubble = null;
            currentClaudeText = '';
            highlightCodeBlocks();
            addCopyButtons();
            scrollToBottom();
            break;
    }
}

// ══════════════════════════════════════════════════════════
//  UI Functions
// ══════════════════════════════════════════════════════════

function setStatus(text, className) {
    statusEl.textContent = text;
    statusEl.className = `status status-${className}`;
}

function addUserMessage(text) {
    const msgEl = document.createElement('div');
    msgEl.className = 'message message-user';
    msgEl.innerHTML = `<div class="bubble">${escapeHtml(text)}</div>`;
    messagesEl.appendChild(msgEl);
    scrollToBottom();
}

function addClaudeMessage(text) {
    const msgEl = document.createElement('div');
    msgEl.className = 'message message-claude';
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    bubble.innerHTML = renderMarkdown(text);
    msgEl.appendChild(bubble);
    messagesEl.appendChild(msgEl);
    return bubble;
}

function updateClaudeBubble(bubble, text) {
    if (!bubble) return;
    bubble.innerHTML = renderMarkdown(text);
}

function showThinking(bubble) {
    if (!bubble) return;
    bubble.innerHTML = `
        <div class="thinking">
            <div class="thinking-dot"></div>
            <div class="thinking-dot"></div>
            <div class="thinking-dot"></div>
        </div>
    `;
}

function hideThinking(bubble) {
    if (!bubble) return;
    const thinking = bubble.querySelector('.thinking');
    if (thinking) thinking.remove();
}

function scrollToBottom() {
    requestAnimationFrame(() => {
        chatContainer.scrollTop = chatContainer.scrollHeight;
    });
}

// ══════════════════════════════════════════════════════════
//  Command Block (! prefix results)
// ══════════════════════════════════════════════════════════

function addCommandBlock(command) {
    const msgEl = document.createElement('div');
    msgEl.className = 'message message-cmd';

    const block = document.createElement('div');
    block.className = 'cmd-block';

    const header = document.createElement('div');
    header.className = 'cmd-header';
    header.innerHTML = `<span class="cmd-prompt">$</span> <span class="cmd-command">${escapeHtml(command)}</span>`;
    block.appendChild(header);

    const output = document.createElement('pre');
    output.className = 'cmd-output';
    block.appendChild(output);

    msgEl.appendChild(block);
    messagesEl.appendChild(msgEl);
    scrollToBottom();
    return block;
}

function updateCommandBlock(block, text) {
    if (!block) return;
    const output = block.querySelector('.cmd-output');
    if (output) {
        output.textContent = text;
    }
}

function finalizeCommandBlock(block, exitCode) {
    if (!block) return;
    const footer = document.createElement('div');
    footer.className = `cmd-footer ${exitCode === 0 ? 'success' : 'error'}`;
    footer.textContent = exitCode === 0 ? '✓ 完成' : `✗ Exit code: ${exitCode}`;
    block.appendChild(footer);
}

// ══════════════════════════════════════════════════════════
//  Markdown Rendering
// ══════════════════════════════════════════════════════════

function renderMarkdown(text) {
    if (!text) return '';
    if (typeof marked !== 'undefined') {
        try {
            return marked.parse(text);
        } catch (_) {
            return escapeHtml(text);
        }
    }
    return escapeHtml(text).replace(/\n/g, '<br>');
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function highlightCodeBlocks() {
    if (typeof hljs === 'undefined') return;
    document.querySelectorAll('.message-claude pre code:not(.hljs)').forEach((block) => {
        hljs.highlightElement(block);
    });
}

function addCopyButtons() {
    document.querySelectorAll('.message-claude pre').forEach((pre) => {
        if (pre.parentElement.classList.contains('code-block-wrapper')) return;

        const wrapper = document.createElement('div');
        wrapper.className = 'code-block-wrapper';
        pre.parentNode.insertBefore(wrapper, pre);
        wrapper.appendChild(pre);

        const btn = document.createElement('button');
        btn.className = 'copy-btn';
        btn.textContent = '複製';
        btn.addEventListener('click', () => {
            const code = pre.querySelector('code');
            navigator.clipboard.writeText(code.textContent).then(() => {
                btn.textContent = '✓ 已複製';
                btn.classList.add('copied');
                setTimeout(() => {
                    btn.textContent = '複製';
                    btn.classList.remove('copied');
                }, 2000);
            });
        });
        wrapper.appendChild(btn);
    });
}

// ══════════════════════════════════════════════════════════
//  Send Message
// ══════════════════════════════════════════════════════════

function sendMessage() {
    const text = inputEl.value.trim();
    if (!text || isProcessing || !ws || ws.readyState !== WebSocket.OPEN || !currentSessionId) {
        return;
    }

    addUserMessage(text);
    ws.send(JSON.stringify({ message: text, session_id: currentSessionId }));

    inputEl.value = '';
    inputEl.style.height = 'auto';
    sendBtn.disabled = true;
}

// ══════════════════════════════════════════════════════════
//  Event Listeners
// ══════════════════════════════════════════════════════════

sendBtn.addEventListener('click', sendMessage);

inputEl.addEventListener('input', () => {
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + 'px';
    sendBtn.disabled = !inputEl.value.trim() || isProcessing;
});

inputEl.addEventListener('keydown', (e) => {
    // isComposing: 中文/日文/韓文 IME 正在選字中，不要送出
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        sendMessage();
    }
});

// Prevent iOS zoom on input focus, scroll to bottom
inputEl.addEventListener('focus', () => {
    setTimeout(scrollToBottom, 300);
});

// ══════════════════════════════════════════════════════════
//  Interactive Terminal (xterm.js)
// ══════════════════════════════════════════════════════════

function getTerminalTheme() {
    const isDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    return isDark ? {
        background: '#000000',
        foreground: '#f5f5f7',
        cursor: '#f5f5f7',
        selectionBackground: '#44475a',
    } : {
        background: '#ffffff',
        foreground: '#1d1d1f',
        cursor: '#1d1d1f',
        selectionBackground: '#b4d5fe',
    };
}

function initTerminal() {
    if (term) return; // Already initialized
    if (typeof Terminal === 'undefined') {
        console.error('[Term] xterm.js not loaded');
        return;
    }

    term = new Terminal({
        cursorBlink: true,
        fontSize: 14,
        fontFamily: "'SF Mono', 'Menlo', 'Monaco', 'Courier New', monospace",
        theme: getTerminalTheme(),
        allowProposedApi: true,
    });

    fitAddon = new FitAddon.FitAddon();
    term.loadAddon(fitAddon);

    if (typeof WebLinksAddon !== 'undefined') {
        term.loadAddon(new WebLinksAddon.WebLinksAddon());
    }

    term.open(terminalContainer);
    fitAddon.fit();

    // Connect terminal WebSocket
    connectTerminalWS();

    // Handle user input → send to PTY
    term.onData((data) => {
        if (termWs && termWs.readyState === WebSocket.OPEN) {
            termWs.send(new Blob([new TextEncoder().encode(data)]));
        }
    });

    // Handle resize → notify server
    term.onResize(({ rows, cols }) => {
        if (termWs && termWs.readyState === WebSocket.OPEN) {
            termWs.send(JSON.stringify({ type: 'resize', rows, cols }));
        }
    });

    // Fit on window resize
    window.addEventListener('resize', () => {
        if (activeTab === 'terminal' && fitAddon) {
            fitAddon.fit();
        }
    });
}

function connectTerminalWS() {
    if (termWs && termWs.readyState <= WebSocket.OPEN) return;

    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    termWs = new WebSocket(`${protocol}//${location.host}/ws/terminal`);
    termWs.binaryType = 'arraybuffer';

    termWs.onopen = () => {
        console.log('[TermWS] Connected');
        term.write('\r\n\x1b[32m● Terminal connected\x1b[0m\r\n\r\n');
        // Send initial size
        if (fitAddon) {
            fitAddon.fit();
            const dims = fitAddon.proposeDimensions();
            if (dims) {
                termWs.send(JSON.stringify({
                    type: 'resize',
                    rows: dims.rows,
                    cols: dims.cols,
                }));
            }
        }
    };

    termWs.onmessage = (event) => {
        if (event.data instanceof ArrayBuffer) {
            term.write(new Uint8Array(event.data));
        } else {
            term.write(event.data);
        }
    };

    termWs.onclose = (e) => {
        console.log('[TermWS] Closed:', e.code);
        if (term) {
            term.write('\r\n\x1b[31m● Terminal disconnected\x1b[0m\r\n');
        }
        // Reconnect after delay if terminal tab is active
        if (activeTab === 'terminal') {
            setTimeout(connectTerminalWS, 3000);
        }
    };

    termWs.onerror = (e) => {
        console.error('[TermWS] Error:', e);
    };
}

// Listen for theme changes
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (term) {
        term.options.theme = getTerminalTheme();
    }
});

// ══════════════════════════════════════════════════════════
//  Initialize
// ══════════════════════════════════════════════════════════

checkAuth();
