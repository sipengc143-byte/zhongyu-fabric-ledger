"""
Agent 独立存储层（agent_data.db）

为什么不用原来的 fabric_ledger.db？
1. 切回原始 main 分支时，老账本数据库 100% 原封不动、零表结构污染。
2. 网页导出「备份数据库」只备份纯业务账本，绝不会把大模型 API Key 误导出给外人。
3. 自动命中 .gitignore 里的 *.db 规则，不会被误提交到 Git。
"""

import json
import os
import sqlite3
import uuid
from datetime import datetime

AGENT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "agent_data.db",
)

# 预设的国内主流大模型（均兼容 OpenAI Chat Completions 协议）
PROVIDER_PRESETS = {
    "demo": {
        "id": "demo",
        "label": "本地体验模式（免 API Key）",
        "base_url": "",
        "default_model": "local-demo-router",
        "models": ["local-demo-router"],
        "requires_key": False,
        "desc": "无需申请 Key，直接调用真实查账工具并展示完整思考过程（适合零成本体验与验证权限）",
    },
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek 开放平台",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-flash", "deepseek-reasoner"],
        "requires_key": True,
        "desc": "国内直连稳定、微信/支付宝充值，中文查账与工具调用性价比极高",
    },
    "qwen": {
        "id": "qwen",
        "label": "阿里云百炼 · 通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo"],
        "requires_key": True,
        "desc": "阿里云企业级服务、方便开发票，中文财务理解与后续识图生态完善",
    },
    "custom": {
        "id": "custom",
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "default_model": "",
        "models": [],
        "requires_key": True,
        "desc": "支持 Kimi、豆包、智谱、Gemini 兼容接口或本地 Ollama 等任意兼容服务",
    },
}


def _now_str() -> str:
    return datetime.now().isoformat(timespec="seconds")


def get_agent_conn():
    conn = sqlite3.connect(AGENT_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_agent_db():
    """初始化 agent_data.db（幂等，多次调用安全）。"""
    conn = get_agent_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                provider TEXT NOT NULL DEFAULT 'demo',
                base_url TEXT NOT NULL DEFAULT '',
                api_key TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT 'local-demo-router',
                temperature REAL NOT NULL DEFAULT 0.2,
                max_steps INTEGER NOT NULL DEFAULT 6,
                timeout_sec INTEGER NOT NULL DEFAULT 60,
                updated_by TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_sessions (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                user_role TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '新对话',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                trace_json TEXT NOT NULL DEFAULT '[]',
                usage_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES agent_sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_agent_sessions_user
                ON agent_sessions(user_id, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_agent_messages_session
                ON agent_messages(session_id, id ASC);
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO agent_config (
                id, provider, base_url, api_key, model, temperature, max_steps, timeout_sec, updated_by, updated_at
            ) VALUES (1, 'demo', '', '', 'local-demo-router', 0.2, 6, 60, 'system', ?)
            """,
            (_now_str(),),
        )
        conn.commit()
    finally:
        conn.close()


def mask_api_key(key: str) -> str:
    clean = (key or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "****"
    return f"{clean[:4]}****{clean[-4:]}"


def get_agent_config(include_secret: bool = False) -> dict:
    """读取当前大模型配置；默认对 API Key 做脱敏，绝不向前端明文下发密钥。"""
    init_agent_db()
    conn = get_agent_conn()
    try:
        row = conn.execute("SELECT * FROM agent_config WHERE id = 1").fetchone()
        cfg = dict(row) if row else {
            "provider": "demo",
            "base_url": "",
            "api_key": "",
            "model": "local-demo-router",
            "temperature": 0.2,
            "max_steps": 6,
            "timeout_sec": 60,
            "updated_by": "",
            "updated_at": "",
        }
    finally:
        conn.close()

    raw_key = cfg.get("api_key") or ""
    preset = PROVIDER_PRESETS.get(cfg.get("provider"), PROVIDER_PRESETS["custom"])
    result = {
        "provider": cfg.get("provider") or "demo",
        "provider_label": preset["label"],
        "base_url": cfg.get("base_url") or "",
        "model": cfg.get("model") or preset["default_model"],
        "temperature": float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.2),
        "max_steps": int(cfg.get("max_steps") or 6),
        "timeout_sec": int(cfg.get("timeout_sec") or 60),
        "has_api_key": bool(raw_key.strip()),
        "api_key_masked": mask_api_key(raw_key),
        "updated_by": cfg.get("updated_by") or "",
        "updated_at": cfg.get("updated_at") or "",
        "presets": list(PROVIDER_PRESETS.values()),
    }
    if include_secret:
        result["api_key"] = raw_key
    return result


def save_agent_config(payload: dict, updated_by: str = "") -> dict:
    """保存大模型配置（留空 api_key 表示沿用旧密钥，传 clear_api_key=true 则清空）。"""
    init_agent_db()
    current = get_agent_config(include_secret=True)

    provider = str(payload.get("provider") or current["provider"] or "demo").strip().lower()
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"不支持的模型平台: {provider}")
    preset = PROVIDER_PRESETS[provider]

    base_url = str(payload.get("base_url") if payload.get("base_url") is not None else current["base_url"]).strip()
    if provider in ("deepseek", "qwen") and not base_url:
        base_url = preset["base_url"]
    if provider == "demo":
        base_url = ""

    model = str(payload.get("model") if payload.get("model") is not None else current["model"]).strip()
    if not model:
        model = preset["default_model"]

    if payload.get("clear_api_key"):
        api_key = ""
    elif "api_key" in payload and payload["api_key"] is not None:
        incoming = str(payload["api_key"]).strip()
        api_key = incoming if incoming else current["api_key"]
    else:
        api_key = current["api_key"]

    try:
        temperature = float(payload.get("temperature", current["temperature"]))
    except (TypeError, ValueError):
        temperature = 0.2
    temperature = max(0.0, min(1.0, round(temperature, 2)))

    try:
        max_steps = int(payload.get("max_steps", current["max_steps"]))
    except (TypeError, ValueError):
        max_steps = 6
    max_steps = max(1, min(10, max_steps))

    try:
        timeout_sec = int(payload.get("timeout_sec", current["timeout_sec"]))
    except (TypeError, ValueError):
        timeout_sec = 60
    timeout_sec = max(10, min(180, timeout_sec))

    conn = get_agent_conn()
    try:
        conn.execute(
            """
            UPDATE agent_config
            SET provider = ?, base_url = ?, api_key = ?, model = ?,
                temperature = ?, max_steps = ?, timeout_sec = ?,
                updated_by = ?, updated_at = ?
            WHERE id = 1
            """,
            (provider, base_url, api_key, model, temperature, max_steps, timeout_sec, updated_by, _now_str()),
        )
        conn.commit()
    finally:
        conn.close()

    return get_agent_config(include_secret=False)


def create_or_get_session(session_id: str, user: dict, first_title: str = "新对话") -> str:
    """获取或新建属于当前用户的会话（严格隔离不同用户的聊天记录）。"""
    init_agent_db()
    now = _now_str()
    clean_title = (first_title or "新对话").strip().replace("\n", " ")[:28] or "新对话"
    conn = get_agent_conn()
    try:
        if session_id:
            row = conn.execute(
                "SELECT id FROM agent_sessions WHERE id = ? AND user_id = ?",
                (session_id, int(user["id"])),
            ).fetchone()
            if row:
                return row["id"]
        new_id = uuid.uuid4().hex[:16]
        conn.execute(
            """
            INSERT INTO agent_sessions (id, user_id, username, user_role, title, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id, int(user["id"]), user["username"], user["role"], clean_title, now, now),
        )
        conn.commit()
        return new_id
    finally:
        conn.close()


def append_message(
    session_id: str,
    role: str,
    content: str,
    trace: list | None = None,
    usage: dict | None = None,
) -> int:
    init_agent_db()
    now = _now_str()
    conn = get_agent_conn()
    try:
        cur = conn.execute(
            """
            INSERT INTO agent_messages (session_id, role, content, trace_json, usage_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                role,
                content,
                json.dumps(trace or [], ensure_ascii=False),
                json.dumps(usage or {}, ensure_ascii=False),
                now,
            ),
        )
        conn.execute("UPDATE agent_sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_user_sessions(user_id: int, limit: int = 20) -> list[dict]:
    init_agent_db()
    conn = get_agent_conn()
    try:
        rows = conn.execute(
            """
            SELECT s.id, s.title, s.created_at, s.updated_at,
                   (SELECT COUNT(*) FROM agent_messages m WHERE m.session_id = s.id) AS message_count
            FROM agent_sessions s
            WHERE s.user_id = ?
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (int(user_id), int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_session_messages(session_id: str, user_id: int) -> list[dict]:
    init_agent_db()
    conn = get_agent_conn()
    try:
        owner = conn.execute(
            "SELECT id FROM agent_sessions WHERE id = ? AND user_id = ?",
            (session_id, int(user_id)),
        ).fetchone()
        if not owner:
            return []
        rows = conn.execute(
            "SELECT id, role, content, trace_json, usage_json, created_at FROM agent_messages WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        out = []
        for r in rows:
            try:
                trace = json.loads(r["trace_json"] or "[]")
            except Exception:
                trace = []
            try:
                usage = json.loads(r["usage_json"] or "{}")
            except Exception:
                usage = {}
            out.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "trace": trace,
                    "usage": usage,
                    "created_at": r["created_at"],
                }
            )
        return out
    finally:
        conn.close()


def delete_user_session(session_id: str, user_id: int) -> bool:
    init_agent_db()
    conn = get_agent_conn()
    try:
        cur = conn.execute(
            "DELETE FROM agent_sessions WHERE id = ? AND user_id = ?",
            (session_id, int(user_id)),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
