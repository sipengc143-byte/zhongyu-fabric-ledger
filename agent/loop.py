"""
账务 Agent 核心主循环（ReAct / Tool-Calling Engine）

这段代码就是 Agent 真正的“发动机”，全程不到 180 行，核心流程就 4 步：
  1. 拼装上下文：系统规矩（System Prompt）+ 历史对话 + 用户新问题
  2. 发给大模型：附上当前角色可用的只读查账工具说明书（Tools Schema）
  3. 如果模型决定调工具（tool_calls）：逐个执行工具 -> 记录思考过程 Trace -> 把真实账本结果喂回模型 -> 回到第 2 步
  4. 如果模型不再调工具（或到达步数上限）：输出最终带单号证据的中文结论，并把记录存进 agent_data.db
"""

import time
from datetime import datetime

from agent.llm import LLMError, call_openai_compatible, demo_chat_completion
from agent.store import (
    append_message,
    create_or_get_session,
    get_agent_config,
    get_session_messages,
)
from agent.tools import execute_tool, get_openai_tools_for_role


def build_system_prompt(user: dict, year: str = "", month: str = "") -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    role = user.get("role") or "业务员"
    period_desc = "全部时间"
    if year and month:
        period_desc = f"{year}年{int(month)}月"
    elif year:
        period_desc = f"{year}年全年"

    role_guard = ""
    if role == "仓管":
        role_guard = (
            "\n- 【权限红线】当前登录者角色为「仓管」，严禁透露或推算公司毛利、毛利率、净利、销售成本或业务员提成；"
            "若对方询问利润/提成，请直接礼貌说明仓管账号无权查看利润与提成数据。"
        )

    return f"""你是「众裕纺织财务系统」的专属账务 Agent 助手（当前为 Phase 1 纯只读查账阶段）。

【当前上下文】
- 今天日期：{today}
- 当前用户：{user.get('display_name') or user.get('username')}（角色：{role}）
- 页面顶部当前筛选账期：{period_desc}（若用户未指定时间范围且问“本月/当前账期”，可参考此账期；若问累计欠款/总账/全部预警，优先查累计口径）

【必须遵守的 5 条铁律】
1. 绝不凭空编造数字或自己心算总额：凡涉及金额、欠款、米数、损耗率、库存、利润、缸号进度，必须先调用对应的查账工具拿到系统真实数据再回答。
2. 跨模块问题主动多步调用：例如用户同时问“预警、应收和白坯库存”或“某缸损耗原因”，请连续或并行调用多个工具交叉核对，不要偷懒只查一半。
3. 回答要有证据：尽量列出具体单号（如 XS...、CG...）、缸号（如 G2606-001）、往来单位名与准确金额（保留两位小数），用简洁的要点或小表格呈现。
4. 当前仅支持只读查账：如果用户让你直接新增单据、改库存、录收款或红冲，请明确说明当前版本为只读查账助手，不会改动账本，并提示对方到对应页面操作（第二期将开放草案确认录单）。
5. 遇工具报错或单位名模糊时，主动向用户说明或给出候选单位让对方确认。{role_guard}"""


def _collect_demo_context(conn, year: str, month: str) -> dict:
    """仅为本地免 Key 体验模式收集轻量单位/业务员名单，便于关键词识别。"""
    try:
        partners = [
            {"name": r["name"], "category": r["category"], "sub_type": r["sub_type"]}
            for r in conn.execute("SELECT name, category, sub_type FROM partners").fetchall()
        ]
    except Exception:
        partners = []
    try:
        salespersons = [r["name"] for r in conn.execute("SELECT name FROM salespersons").fetchall()]
    except Exception:
        salespersons = []
    return {
        "year": year,
        "month": month,
        "known_partners": partners,
        "known_salespersons": salespersons,
    }


def run_agent_chat(
    conn,
    user: dict,
    message: str,
    services: dict,
    session_id: str = "",
    year: str = "",
    month: str = "",
    llm_caller=None,
) -> dict:
    """
    执行一次完整的账务 Agent 对话并返回回复、思考过程 Trace 与 Token 用量。

    参数：
      conn: 指向 fabric_ledger.db 的只读 SQLite 连接（建议已开启 PRAGMA query_only = ON）
      user: 当前登录用户信息（含 id, username, display_name, role）
      message: 用户提问文本
      services: 从 server.py 注入的权威查账函数字典
      session_id: 会话 ID（留空自动新建）
      year / month: 页面当前全局账期筛选
      llm_caller: 可选测试替身函数 (config, messages, tools) -> resp_dict
    """
    clean_msg = (message or "").strip()
    if not clean_msg:
        raise ValueError("请输入想查询的账务问题")

    t_start = time.perf_counter()
    config = get_agent_config(include_secret=True)
    provider = config.get("provider") or "demo"
    max_steps = int(config.get("max_steps") or 6)

    # 1. 创建/读取当前用户的隔离会话，拉取最近 8 条对话作为短期记忆
    sid = create_or_get_session(session_id, user, first_title=clean_msg)
    history = get_session_messages(sid, int(user["id"]))[-8:]

    # 2. 按当前角色生成可见工具清单（仓管在此处就看不到利润报表工具）
    tools = get_openai_tools_for_role(user.get("role") or "")

    messages = [{"role": "system", "content": build_system_prompt(user, year=year, month=month)}]
    for h in history:
        if h["role"] in ("user", "assistant"):
            messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": clean_msg})

    # 记录本轮用户消息
    append_message(sid, "user", clean_msg)

    demo_ctx = _collect_demo_context(conn, year, month) if (provider == "demo" and llm_caller is None) else None

    def invoke_model(cur_messages, cur_tools):
        if llm_caller is not None:
            return llm_caller(config, cur_messages, cur_tools)
        if provider == "demo":
            return demo_chat_completion(cur_messages, cur_tools, context_meta=demo_ctx)
        return call_openai_compatible(config, cur_messages, cur_tools)

    trace: list[dict] = []
    usage_total = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "steps": 0,
        "tool_calls_count": 0,
        "provider": provider,
        "model": config.get("model") or "",
        "elapsed_ms": 0,
    }
    final_answer = ""
    hit_step_limit = False

    # 3. 核心 ReAct 工具调用循环
    for step in range(1, max_steps + 1):
        usage_total["steps"] = step
        try:
            resp = invoke_model(messages, tools)
        except LLMError as e:
            # 保留清晰错误提示，不让前端白屏
            err_text = f"⚠️ 模型调用失败：{e}"
            usage_total["elapsed_ms"] = int((time.perf_counter() - t_start) * 1000)
            append_message(sid, "assistant", err_text, trace=trace, usage=usage_total)
            return {
                "ok": False,
                "error": str(e),
                "session_id": sid,
                "answer": err_text,
                "trace": trace,
                "usage": usage_total,
            }

        u = resp.get("usage") or {}
        usage_total["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
        usage_total["completion_tokens"] += int(u.get("completion_tokens") or 0)
        usage_total["total_tokens"] += int(u.get("total_tokens") or 0)
        if resp.get("model"):
            usage_total["model"] = resp["model"]

        tool_calls = resp.get("tool_calls") or []
        content = (resp.get("content") or "").strip()

        # 模型没有再调用工具 -> 拿到最终答案，结束循环
        if not tool_calls:
            final_answer = content or "已完成查询，但模型未返回文字说明。"
            break

        # 把模型发出的 tool_calls 消息按标准格式写回上下文
        messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": tc.get("raw_arguments") or "{}",
                        },
                    }
                    for tc in tool_calls
                ],
            }
        )

        # 逐个执行只读工具并把结果喂回模型
        for tc in tool_calls:
            exec_res = execute_tool(
                conn=conn,
                user=user,
                tool_name=tc["name"],
                arguments=tc.get("arguments") or {},
                services=services,
            )
            usage_total["tool_calls_count"] += 1
            trace.append(
                {
                    "step": step,
                    "tool_name": exec_res["tool_name"],
                    "tool_label": exec_res["tool_label"],
                    "arguments": exec_res["arguments"],
                    "ok": exec_res["ok"],
                    "blocked": exec_res["blocked"],
                    "duration_ms": exec_res["duration_ms"],
                    "summary": exec_res["summary"],
                    "route_hint": exec_res["route_hint"],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": tc["name"],
                    "content": exec_res["payload_json"],
                }
            )

        if step == max_steps:
            hit_step_limit = True

    # 4. 熔断兜底：若达到最大步数模型仍想调工具，则禁用工具强制汇总已有证据
    if hit_step_limit and not final_answer:
        messages.append(
            {
                "role": "user",
                "content": "已达到单次查账最大工具步数上限，请直接基于以上已查到的工具结果，给用户整理清晰准确的中文结论，不要再调用工具。",
            }
        )
        try:
            resp = invoke_model(messages, None)
            final_answer = (resp.get("content") or "").strip() or "已完成多步查询，请展开上方查账思考过程查看明细。"
            u = resp.get("usage") or {}
            usage_total["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage_total["completion_tokens"] += int(u.get("completion_tokens") or 0)
            usage_total["total_tokens"] += int(u.get("total_tokens") or 0)
        except LLMError:
            final_answer = "已达到最大查账步数，请展开上方「查账思考过程」查看已获取的数据摘要。"

    usage_total["elapsed_ms"] = int((time.perf_counter() - t_start) * 1000)

    # 5. 保存助手回复与完整 Trace 到独立 agent_data.db
    append_message(sid, "assistant", final_answer, trace=trace, usage=usage_total)

    return {
        "ok": True,
        "session_id": sid,
        "answer": final_answer,
        "trace": trace,
        "usage": usage_total,
    }
