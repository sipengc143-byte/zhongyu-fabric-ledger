"""
账务 Agent 独立模块（Phase 1：纯只读经营查账助手）

设计原则：
1. 零第三方依赖：仅使用 Python 标准库，保持项目轻量易运行。
2. 数据完全隔离：Agent 自己的模型配置、会话与思考过程存放在独立 agent_data.db，
   绝不改动原始 fabric_ledger.db 的任何表结构。
3. 算账 100% 复用现有口径：不让大模型自己心算，全部通过只读工具调用原系统口径。
4. 权限硬隔离：工具列表与执行层双重校验当前登录用户角色（仓管严禁查利润/提成）。
"""

from agent.loop import run_agent_chat, run_agent_chat_stream
from agent.llm import test_llm_connection
from agent.store import (
    AGENT_DB_PATH,
    PROVIDER_PRESETS,
    delete_user_session,
    get_agent_config,
    get_session_messages,
    init_agent_db,
    list_user_sessions,
    save_agent_config,
)

__all__ = [
    "AGENT_DB_PATH",
    "PROVIDER_PRESETS",
    "init_agent_db",
    "get_agent_config",
    "save_agent_config",
    "list_user_sessions",
    "get_session_messages",
    "delete_user_session",
    "test_llm_connection",
    "run_agent_chat",
    "run_agent_chat_stream",
]
