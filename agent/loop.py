"""
账务 Agent 核心主循环（ReAct / Tool-Calling Engine · 支持实时 SSE 流式推送）

核心流程 4 步：
  1. 拼装上下文：系统规矩（System Prompt）+ 历史对话 + 用户新问题
  2. 发给大模型：附上当前角色可用的只读查账工具说明书（Tools Schema）
  3. 如果模型决定调工具（tool_calls）：
     - 完整保留模型返回的扩展签名（如 Gemini 3/4 的 extra_content.google.thought_signature）
     - 逐个执行只读工具 -> 实时推送 Trace 步骤 -> 把瘦身后的真实账本结果喂回模型 -> 回到第 2 步
  4. 如果模型直接回答（流式逐字推送 delta）：保存回复、Trace 与 Token 用量到 agent_data.db
"""

import time
from datetime import datetime

from agent.llm import (
    LLMError,
    call_openai_compatible,
    call_openai_compatible_stream,
    demo_chat_completion,
)
from agent.store import (
    append_message,
    create_or_get_session,
    get_agent_config,
    get_session_messages,
)
from agent.tools import TOOL_REGISTRY, execute_tool, get_openai_tools_for_role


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
3. 回答要有证据：尽量列出具体单号（如 XS...、CG...）、缸号（如 G2606-001）、往来单位名与准确金额（保留两位小数），用简洁的要点呈现。
4. 当前仅支持只读查账：如果用户让你直接新增单据、改库存、录收款或红冲，请明确说明当前版本为只读查账助手，不会改动账本，并提示对方到对应页面操作（第二期将开放草案确认录单）。
5. 遇工具报错或单位名模糊时，主动向用户说明或给出候选单位让对方确认。{role_guard}"""


def _collect_demo_context(conn, year: str, month: str) -> dict:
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


def _build_assistant_tool_call_message(resp: dict) -> dict:
    """
    构造写回上下文的 assistant(tool_calls) 消息。
    关键：完整透传每个 tool_call 上的 extra_content（Gemini thought_signature）
    以及消息级 extra_content / reasoning_content，防止多轮工具调用报 HTTP 400。
    """
    tc_payloads = []
    for tc in resp.get("tool_calls") or []:
        item = {
            "id": tc["id"],
            "type": "function",
            "function": {
                "name": tc["name"],
                "arguments": tc.get("raw_arguments") or "{}",
            },
        }
        if tc.get("extra_content") is not None:
            item["extra_content"] = tc["extra_content"]
        tc_payloads.append(item)

    msg = {
        "role": "assistant",
        "content": (resp.get("content") or "").strip() or None,
        "tool_calls": tc_payloads,
    }
    if resp.get("extra_content") is not None:
        msg["extra_content"] = resp["extra_content"]
    if resp.get("reasoning_content") is not None:
        msg["reasoning_content"] = resp["reasoning_content"]
    return msg


def run_agent_chat_stream(
    conn,
    user: dict,
    message: str,
    services: dict,
    session_id: str = "",
    year: str = "",
    month: str = "",
    llm_caller=None,
    enable_stream: bool = True,
):
    """
    流式生成器版 Agent 主循环，逐步 yield 结构化事件供 SSE 实时推送：
      - {"type": "session", "session_id": "..."}
      - {"type": "status", "text": "..."}
      - {"type": "tool_start", "step": 1, "tool_name": "...", "tool_label": "...", "arguments": {...}}
      - {"type": "tool_end", "entry": {...trace_entry...}}
      - {"type": "delta", "text": "..."}   # 实时流式文字片段
      - {"type": "done", "result": {...}}  # 最终完整结果（含 answer / trace / usage）
    """
    clean_msg = (message or "").strip()
    if not clean_msg:
        raise ValueError("请输入想查询的账务问题")

    t_start = time.perf_counter()
    config = get_agent_config(include_secret=True)
    provider = config.get("provider") or "demo"
    max_steps = int(config.get("max_steps") or 6)

    sid = create_or_get_session(session_id, user, first_title=clean_msg)
    history = get_session_messages(sid, int(user["id"]))[-8:]
    tools = get_openai_tools_for_role(user.get("role") or "")

    yield {"type": "session", "session_id": sid}

    messages = [{"role": "system", "content": build_system_prompt(user, year=year, month=month)}]
    for h in history:
        if h["role"] in ("user", "assistant"):
            messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": clean_msg})

    append_message(sid, "user", clean_msg)

    demo_ctx = _collect_demo_context(conn, year, month) if (provider == "demo" and llm_caller is None) else None

    trace: list[dict] = []
    usage_total = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "steps": 0,
        "tool_calls_count": 0,
        "retries": 0,
        "provider": provider,
        "model": config.get("model") or "",
        "elapsed_ms": 0,
    }
    final_answer = ""
    hit_step_limit = False

    def call_model_step(cur_messages, cur_tools, event_queue: list):
        def _on_status(msg_txt: str):
            event_queue.append({"type": "status", "text": msg_txt})

        def _on_delta(piece: str):
            event_queue.append({"type": "delta", "text": piece})

        if llm_caller is not None:
            return llm_caller(config, cur_messages, cur_tools)
        if provider == "demo":
            return demo_chat_completion(cur_messages, cur_tools, context_meta=demo_ctx)
        if enable_stream:
            return call_openai_compatible_stream(
                config, cur_messages, cur_tools, on_delta=_on_delta, on_status=_on_status
            )
        return call_openai_compatible(config, cur_messages, cur_tools, on_status=_on_status)

    # 3. 核心 ReAct 循环（支持实时 SSE 推送）
    for step in range(1, max_steps + 1):
        usage_total["steps"] = step
        yield {
            "type": "status",
            "text": "正在分析问题并规划查账步骤..." if step == 1 else f"正在综合第 {step - 1} 轮数据继续推理...",
        }

        pending_events: list[dict] = []
        # 当使用真实流式接口时，直接在循环里实时逐块产出事件
        if llm_caller is None and provider != "demo" and enable_stream:
            # 用回调队列难以跨线程实时 yield，这里采用同步微队列生成器替代：
            pass

        try:
            if llm_caller is None and provider != "demo" and enable_stream:
                resp = None
                for item in _stream_remote_step(config, messages, tools):
                    if item["type"] == "_resp":
                        resp = item["resp"]
                    else:
                        yield item
            else:
                resp = call_model_step(messages, tools, pending_events)
                for ev in pending_events:
                    yield ev
        except LLMError as e:
            err_text = f"⚠️ 模型调用失败：{e}"
            usage_total["elapsed_ms"] = int((time.perf_counter() - t_start) * 1000)
            append_message(sid, "assistant", err_text, trace=trace, usage=usage_total)
            result = {
                "ok": False,
                "error": str(e),
                "session_id": sid,
                "answer": err_text,
                "trace": trace,
                "usage": usage_total,
            }
            yield {"type": "done", "result": result}
            return

        u = resp.get("usage") or {}
        usage_total["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
        usage_total["completion_tokens"] += int(u.get("completion_tokens") or 0)
        usage_total["total_tokens"] += int(u.get("total_tokens") or 0)
        usage_total["retries"] += int(resp.get("retries") or 0)
        if resp.get("model"):
            usage_total["model"] = resp["model"]

        tool_calls = resp.get("tool_calls") or []
        content = (resp.get("content") or "").strip()

        if not tool_calls:
            final_answer = content or "已完成查询，但模型未返回文字说明。"
            # 对于本地 demo 或非流式测试替身，也补发一次 delta 事件保持统一协议
            if llm_caller is not None or provider == "demo" or not enable_stream:
                yield {"type": "delta", "text": final_answer}
            break

        if content:
            yield {"type": "reset_draft"}
        messages.append(_build_assistant_tool_call_message(resp))

        for tc in tool_calls:
            tname = tc["name"]
            tlabel = (TOOL_REGISTRY.get(tname) or {}).get("label") or tname
            yield {
                "type": "tool_start",
                "step": step,
                "tool_name": tname,
                "tool_label": tlabel,
                "arguments": tc.get("arguments") or {},
            }
            exec_res = execute_tool(
                conn=conn,
                user=user,
                tool_name=tname,
                arguments=tc.get("arguments") or {},
                services=services,
            )
            usage_total["tool_calls_count"] += 1
            entry = {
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
            trace.append(entry)
            yield {"type": "tool_end", "entry": entry}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": tname,
                    "content": exec_res["payload_json"],
                }
            )

        if step == max_steps:
            hit_step_limit = True

    if hit_step_limit and not final_answer:
        yield {"type": "status", "text": "已达最大查账步数上限，正在汇总已有结果..."}
        messages.append(
            {
                "role": "user",
                "content": "已达到单次查账最大工具步数上限，请直接基于以上已查到的工具结果，给用户整理清晰准确的中文结论，不要再调用工具。",
            }
        )
        try:
            if llm_caller is None and provider != "demo" and enable_stream:
                resp = None
                for item in _stream_remote_step(config, messages, None):
                    if item["type"] == "_resp":
                        resp = item["resp"]
                    else:
                        yield item
            else:
                resp = call_model_step(messages, None, [])
                if resp.get("content"):
                    yield {"type": "delta", "text": resp["content"]}
            final_answer = (resp.get("content") or "").strip() or "已完成多步查询，请展开上方查账思考过程查看明细。"
            u = resp.get("usage") or {}
            usage_total["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage_total["completion_tokens"] += int(u.get("completion_tokens") or 0)
            usage_total["total_tokens"] += int(u.get("total_tokens") or 0)
        except LLMError:
            final_answer = "已达到最大查账步数，请展开上方「查账思考过程」查看已获取的数据摘要。"

    usage_total["elapsed_ms"] = int((time.perf_counter() - t_start) * 1000)
    append_message(sid, "assistant", final_answer, trace=trace, usage=usage_total)

    result = {
        "ok": True,
        "session_id": sid,
        "answer": final_answer,
        "trace": trace,
        "usage": usage_total,
    }
    yield {"type": "done", "result": result}


def _stream_remote_step(config: dict, messages: list[dict], tools: list[dict] | None):
    """用后台线程 + Queue 桥接 call_openai_compatible_stream，实现真正的零阻塞实时逐字 yield。"""
    import queue
    import threading

    q: queue.Queue = queue.Queue()
    sentinel = object()

    def worker():
        try:
            resp = call_openai_compatible_stream(
                config,
                messages,
                tools,
                on_delta=lambda piece: q.put({"type": "delta", "text": piece}),
                on_status=lambda text: q.put({"type": "status", "text": text}),
            )
            q.put({"type": "_resp", "resp": resp})
        except BaseException as exc:
            q.put({"type": "_err", "exc": exc})
        finally:
            q.put(sentinel)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    while True:
        item = q.get()
        if item is sentinel:
            break
        if isinstance(item, dict) and item.get("type") == "_err":
            raise item["exc"]
        yield item
    t.join(timeout=2)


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
    """兼容同步 JSON 接口 `/api/agent/chat`：消费流式主循环并返回最终结果字典。"""
    final_result = None
    for ev in run_agent_chat_stream(
        conn=conn,
        user=user,
        message=message,
        services=services,
        session_id=session_id,
        year=year,
        month=month,
        llm_caller=llm_caller,
        enable_stream=False,
    ):
        if ev.get("type") == "done":
            final_result = ev["result"]
    return final_result or {
        "ok": False,
        "error": "Agent 未返回结果",
        "session_id": session_id,
        "answer": "⚠️ Agent 未返回结果",
        "trace": [],
        "usage": {},
    }
