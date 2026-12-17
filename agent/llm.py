"""
大模型通信层（零依赖 OpenAI 兼容协议客户端 + 本地体验路由器）

核心原理说明：
无论是 DeepSeek、阿里云百炼（通义千问）、Kimi 还是豆包，都支持标准的
POST {base_url}/chat/completions 接口。本文件直接用 Python 标准库 urllib 发起请求，
避免装一堆第三方依赖包，同时提供：
1. 标准化的 tool_calls 解析
2. 友好的中文报错提示（Key 错误、余额不足、网络超时等）
3. 「本地体验模式（demo）」：没填 API Key 时也能真实驱动 Agent 主循环调工具查账
"""

import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.request

MAX_RETRIES = 2
RETRY_BASE_DELAY = 1.2
_RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}


class LLMError(Exception):
    """模型调用失败时抛出，附带对用户友好的中文说明。"""


def _build_completions_url(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise LLMError("尚未填写模型接口地址（Base URL），请在「设置 → 账务助手」中配置。")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _parse_tool_args(raw_args) -> dict:
    if isinstance(raw_args, dict):
        return raw_args
    if not raw_args:
        return {}
    try:
        parsed = json.loads(str(raw_args))
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        return {}


def _is_gemini_openai_endpoint(base_url: str) -> bool:
    return "generativelanguage.googleapis.com" in (base_url or "").lower()


def _supports_reasoning_effort(base_url: str, model: str) -> bool:
    """Gemini 2.5+ / 3+ / 4+ 思考模型在 OpenAI 兼容层支持 reasoning_effort='low'，大幅降低首字延迟。"""
    if not _is_gemini_openai_endpoint(base_url):
        return False
    m = (model or "").lower()
    if "1.5" in m or "2.0" in m:
        return False
    return True


def _build_payload(config: dict, messages: list[dict], tools: list[dict] | None, stream: bool = False, include_reasoning_effort: bool = True) -> dict:
    model = (config.get("model") or "").strip()
    base_url = (config.get("base_url") or "").strip()
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(config.get("temperature", 0.2)),
    }
    if stream:
        payload["stream"] = True
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if include_reasoning_effort and _supports_reasoning_effort(base_url, model):
        payload["reasoning_effort"] = "low"
    return payload


def _parse_http_error(e: urllib.error.HTTPError) -> tuple[int, str]:
    err_body = ""
    try:
        err_body = e.read().decode("utf-8", errors="replace")[:600]
    except Exception:
        pass
    finally:
        e.close()
    detail = ""
    try:
        parsed_err = json.loads(err_body)
        if isinstance(parsed_err, list) and parsed_err and isinstance(parsed_err[0], dict):
            parsed_err = parsed_err[0]
        if isinstance(parsed_err, dict):
            detail = (parsed_err.get("error") or {}).get("message") or parsed_err.get("message") or ""
    except Exception:
        detail = err_body.strip()
    return e.code, detail or (e.reason or "")


def _format_http_error(code: int, detail: str) -> str:
    if code == 401:
        return f"API Key 无效或已过期（HTTP 401）。{detail}"
    if code in (402, 429):
        return f"模型账户余额不足或触发频率限制（HTTP {code}）。{detail}"
    if code == 404:
        return f"接口地址或模型名不存在（HTTP 404），请检查 Base URL 与 Model。{detail}"
    return f"大模型接口返回异常（HTTP {code}）：{detail}"


def _normalize_non_stream_data(data: dict, model: str, provider: str) -> dict:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("大模型未返回有效内容（choices 为空）。")

    msg = choices[0].get("message") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )

    tool_calls = []
    for idx, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        tc_obj = {
            "id": tc.get("id") or f"call_{idx + 1}",
            "name": fn.get("name") or "",
            "arguments": _parse_tool_args(raw_args),
            "raw_arguments": raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False),
        }
        # 关键兼容：完整保留 Gemini 3/4 思考模型返回的 extra_content (thought_signature)
        if tc.get("extra_content") is not None:
            tc_obj["extra_content"] = tc["extra_content"]
        tool_calls.append(tc_obj)

    usage_raw = data.get("usage") or {}
    usage = {
        "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
        "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
        "total_tokens": int(usage_raw.get("total_tokens") or 0),
    }
    res = {
        "content": content,
        "tool_calls": tool_calls,
        "usage": usage,
        "model": data.get("model") or model,
        "provider": provider,
    }
    if msg.get("extra_content") is not None:
        res["extra_content"] = msg["extra_content"]
    if msg.get("reasoning_content") is not None:
        res["reasoning_content"] = msg["reasoning_content"]
    return res


def _validate_remote_config(config: dict) -> tuple[str, str, str, str]:
    api_key = (config.get("api_key") or "").strip()
    provider = (config.get("provider") or "custom").strip().lower()
    model = (config.get("model") or "").strip()
    base_url = (config.get("base_url") or "").strip()

    if provider != "custom" and not api_key:
        raise LLMError(
            f"当前平台（{config.get('provider_label') or provider}）尚未填写 API Key。"
            "请前往「设置 → 账务助手模型」填写密钥，或先切换为「本地体验模式」。"
        )
    if not model:
        raise LLMError("尚未指定模型名称（Model），请在「设置 → 账务助手模型」中填写。")
    url = _build_completions_url(base_url)
    return api_key, provider, model, url


def call_openai_compatible(
    config: dict,
    messages: list[dict],
    tools: list[dict] | None = None,
    on_status=None,
) -> dict:
    """向任意 OpenAI 兼容接口发起非流式请求（内置 429/5xx/断网自动重试 + Gemini thought_signature 保留）。"""
    api_key, provider, model, url = _validate_remote_config(config)
    timeout = int(config.get("timeout_sec") or 60)
    include_effort = True
    retries_used = 0

    for attempt in range(MAX_RETRIES + 1):
        payload = _build_payload(config, messages, tools, stream=False, include_reasoning_effort=include_effort)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw)
            result = _normalize_non_stream_data(data, model=model, provider=provider)
            result["retries"] = retries_used
            return result
        except urllib.error.HTTPError as e:
            code, detail = _parse_http_error(e)
            # 若旧模型不识别 reasoning_effort，立刻去掉该参数重试一次
            if code == 400 and include_effort and "reasoning_effort" in detail.lower():
                include_effort = False
                continue
            if code in _RETRYABLE_HTTP_CODES and attempt < MAX_RETRIES:
                retries_used += 1
                wait_s = round(RETRY_BASE_DELAY * (attempt + 1), 1)
                if on_status:
                    on_status(f"模型接口短暂限流/繁忙（HTTP {code}），{wait_s}秒后自动第 {retries_used} 次重试...")
                time.sleep(wait_s)
                continue
            raise LLMError(_format_http_error(code, detail))
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, http.client.IncompleteRead, ssl.SSLError) as e:
            if attempt < MAX_RETRIES:
                retries_used += 1
                wait_s = round(RETRY_BASE_DELAY * (attempt + 1), 1)
                if on_status:
                    on_status(f"网络连接短暂波动，{wait_s}秒后自动第 {retries_used} 次重试...")
                time.sleep(wait_s)
                continue
            if isinstance(e, TimeoutError):
                raise LLMError(f"等待大模型响应超时（超过 {timeout} 秒），请稍后重试或切换响应更快的模型。")
            reason = getattr(e, "reason", str(e))
            raise LLMError(f"无法连接到大模型接口（{reason}），请检查本机网络/代理或接口地址。")
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"解析大模型响应失败：{e}")


def call_openai_compatible_stream(
    config: dict,
    messages: list[dict],
    tools: list[dict] | None = None,
    on_delta=None,
    on_status=None,
) -> dict:
    """
    向任意 OpenAI 兼容接口发起 SSE 流式请求：
    - 边生成边通过 on_delta(text) 逐字推送，大幅降低体感延迟；
    - 增量拼装 tool_calls 并完整保留 Gemini extra_content (thought_signature)；
    - 遇到 429/5xx/瞬断且尚未输出文字时自动指数退避重试。
    """
    api_key, provider, model, url = _validate_remote_config(config)
    timeout = int(config.get("timeout_sec") or 60)
    include_effort = True
    retries_used = 0

    for attempt in range(MAX_RETRIES + 1):
        payload = _build_payload(config, messages, tools, stream=True, include_reasoning_effort=include_effort)
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        emitted_any_delta = False

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                # 兼容某些代理/接口忽略 stream=true 直接返回整包 JSON
                if "application/json" in ctype and "text/event-stream" not in ctype:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    result = _normalize_non_stream_data(data, model=model, provider=provider)
                    if result["content"] and not result["tool_calls"] and on_delta:
                        on_delta(result["content"])
                    result["retries"] = retries_used
                    return result

                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                msg_extra_content = None
                tc_list: list[dict] = []
                tc_by_id: dict[str, dict] = {}
                tc_by_idx: dict[int, dict] = {}
                usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
                resp_model = model

                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        if data_str == "[DONE]":
                            break
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except Exception:
                        continue

                    if chunk.get("model"):
                        resp_model = chunk["model"]
                    if isinstance(chunk.get("usage"), dict):
                        u = chunk["usage"]
                        usage = {
                            "prompt_tokens": int(u.get("prompt_tokens") or usage["prompt_tokens"]),
                            "completion_tokens": int(u.get("completion_tokens") or usage["completion_tokens"]),
                            "total_tokens": int(u.get("total_tokens") or usage["total_tokens"]),
                        }

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or choices[0].get("message") or {}

                    if delta.get("extra_content") is not None:
                        msg_extra_content = delta["extra_content"]
                    if delta.get("reasoning_content"):
                        reasoning_parts.append(str(delta["reasoning_content"]))

                    # 增量拼接 tool_calls：
                    # 兼容 OpenAI（按 index 分流、后续块无 id）与 Gemini 并行调用（多个工具都可能带 index=0 但各自有新 id）
                    for pos, tc in enumerate(delta.get("tool_calls") or []):
                        tc_id = (tc.get("id") or "").strip()
                        raw_idx = tc.get("index")
                        idx_key = int(raw_idx) if raw_idx is not None else pos
                        fn = tc.get("function") or {}

                        if tc_id:
                            slot = tc_by_id.get(tc_id)
                            if slot is None:
                                slot = {"id": tc_id, "name": "", "raw_arguments": "", "extra_content": None}
                                tc_list.append(slot)
                                tc_by_id[tc_id] = slot
                            tc_by_idx[idx_key] = slot
                        else:
                            slot = tc_by_idx.get(idx_key)
                            if slot is None:
                                slot = {"id": f"call_{len(tc_list) + 1}", "name": "", "raw_arguments": "", "extra_content": None}
                                tc_list.append(slot)
                                tc_by_idx[idx_key] = slot

                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["raw_arguments"] += fn["arguments"]
                        if tc.get("extra_content") is not None:
                            slot["extra_content"] = tc["extra_content"]

                    piece = delta.get("content")
                    if piece:
                        if isinstance(piece, list):
                            piece = "".join(
                                p.get("text", "") if isinstance(p, dict) else str(p) for p in piece
                            )
                        piece_str = str(piece)
                        if piece_str:
                            content_parts.append(piece_str)
                            if on_delta and not tc_list:
                                emitted_any_delta = True
                                on_delta(piece_str)

                tool_calls = []
                for idx, slot in enumerate(tc_list):
                    raw_args = slot["raw_arguments"] or "{}"
                    tc_obj = {
                        "id": slot["id"] or f"call_{idx + 1}",
                        "name": slot["name"],
                        "arguments": _parse_tool_args(raw_args),
                        "raw_arguments": raw_args,
                    }
                    if slot["extra_content"] is not None:
                        tc_obj["extra_content"] = slot["extra_content"]
                    tool_calls.append(tc_obj)

                res = {
                    "content": "".join(content_parts),
                    "tool_calls": tool_calls,
                    "usage": usage,
                    "model": resp_model,
                    "provider": provider,
                    "retries": retries_used,
                }
                if msg_extra_content is not None:
                    res["extra_content"] = msg_extra_content
                if reasoning_parts:
                    res["reasoning_content"] = "".join(reasoning_parts)
                return res

        except urllib.error.HTTPError as e:
            code, detail = _parse_http_error(e)
            if code == 400 and include_effort and "reasoning_effort" in detail.lower() and not emitted_any_delta:
                include_effort = False
                continue
            if code in _RETRYABLE_HTTP_CODES and attempt < MAX_RETRIES and not emitted_any_delta:
                retries_used += 1
                wait_s = round(RETRY_BASE_DELAY * (attempt + 1), 1)
                if on_status:
                    on_status(f"模型接口短暂限流/繁忙（HTTP {code}），{wait_s}秒后自动第 {retries_used} 次重试...")
                time.sleep(wait_s)
                continue
            raise LLMError(_format_http_error(code, detail))
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, http.client.IncompleteRead, ssl.SSLError) as e:
            if attempt < MAX_RETRIES and not emitted_any_delta:
                retries_used += 1
                wait_s = round(RETRY_BASE_DELAY * (attempt + 1), 1)
                if on_status:
                    on_status(f"网络连接短暂波动，{wait_s}秒后自动第 {retries_used} 次重试...")
                time.sleep(wait_s)
                continue
            if isinstance(e, TimeoutError):
                raise LLMError(f"等待大模型响应超时（超过 {timeout} 秒），请稍后重试或切换国内高速模型。")
            reason = getattr(e, "reason", str(e))
            raise LLMError(f"无法连接到大模型接口（{reason}），请检查本机网络/代理或接口地址。")
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"流式解析大模型响应失败：{e}")


def test_llm_connection(config: dict) -> dict:
    """在设置页点击「测试连接」时调用，快速验证接口与密钥是否可用。"""
    t0 = time.perf_counter()
    provider = (config.get("provider") or "demo").strip().lower()
    if provider == "demo":
        return {
            "ok": True,
            "provider": "demo",
            "model": "local-demo-router",
            "latency_ms": 1,
            "reply": "本地体验模式运行正常，可直接打开「账务助手」体验真实查账与思考过程。",
        }

    test_cfg = dict(config)
    test_cfg["timeout_sec"] = min(int(config.get("timeout_sec") or 30), 30)
    resp = call_openai_compatible(
        test_cfg,
        messages=[
            {"role": "system", "content": "你是一个连通性测试助手，请只回复两个字：正常"},
            {"role": "user", "content": "请确认连接状态"},
        ],
        tools=None,
    )
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "ok": True,
        "provider": provider,
        "model": resp.get("model") or config.get("model") or "",
        "latency_ms": latency_ms,
        "reply": (resp.get("content") or "正常").strip()[:120],
    }


# ==================== 本地免 Key 体验模式（Demo Router） ====================
# 说明：同样完全走 Agent 主循环（发 tool_calls -> 执行真实工具 -> 汇总结果），
# 让用户在还没申请 DeepSeek / 通义千问 Key 前就能直观看到 Agent 查账与 Trace 面板。


def _extract_period_from_text(text: str, default_year: str = "", default_month: str = "") -> tuple[str, str]:
    year = default_year or ""
    month = default_month or ""
    ym = re.search(r"(20\d{2})\s*[-年/.]\s*(\d{1,2})\s*月?", text)
    if ym:
        return ym.group(1), ym.group(2).zfill(2)
    y_only = re.search(r"(20\d{2})\s*年", text)
    if y_only:
        year = y_only.group(1)
    m_only = re.search(r"(?<!\d)(1[0-2]|0?[1-9])\s*月", text)
    if m_only:
        month = m_only.group(1).zfill(2)
    return year, month


def _fmt_money(v) -> str:
    try:
        return f"¥{float(v or 0):,.2f}"
    except Exception:
        return "¥0.00"


def _fmt_num(v) -> str:
    try:
        n = float(v or 0)
        if abs(n - round(n)) < 1e-6:
            return str(int(round(n)))
        return f"{n:,.2f}".rstrip("0").rstrip(".")
    except Exception:
        return "0"


def demo_chat_completion(
    messages: list[dict],
    tools: list[dict] | None = None,
    context_meta: dict | None = None,
) -> dict:
    """本地体验路由器：第 1 轮根据中文意图发真实 tool_calls，第 2 轮把工具结果整理成简报。"""
    context_meta = context_meta or {}
    allowed_tool_names = {
        (t.get("function") or {}).get("name")
        for t in (tools or [])
        if isinstance(t, dict)
    }

    # 找到最后一条 user 消息，以及其后的 tool 返回消息
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    user_text = str(messages[last_user_idx].get("content") or "") if last_user_idx >= 0 else ""
    tool_msgs = [m for m in messages[last_user_idx + 1 :] if m.get("role") == "tool"]

    # ---------- 第 1 轮：规划要调用的工具 ----------
    if not tool_msgs:
        q = user_text.strip()
        year, month = _extract_period_from_text(
            q,
            default_year=str(context_meta.get("year") or ""),
            default_month=str(context_meta.get("month") or ""),
        )
        asks_profit = any(k in q for k in ("利润", "毛利", "提成", "赚了多少", "净利", "月度趋势", "毛利率"))
        if asks_profit and "get_profit_report" not in allowed_tool_names:
            return {
                "content": (
                    "抱歉，您当前登录的角色为 **仓管**，按照系统权限规定，无权查看**业务利润、毛利率及提成**数据。\n\n"
                    "您仍然可以让我帮您查询：\n"
                    "- 经营预警（高损耗缸号、在制超期、缺料提醒）\n"
                    "- 仓库与白坯待投库存\n"
                    "- 染厂/后整缸号进度与损耗明细"
                ),
                "tool_calls": [],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "model": "local-demo-router",
                "provider": "demo",
            }

        planned = []
        seq = 1

        def add_call(name: str, args: dict):
            nonlocal seq
            if name in allowed_tool_names:
                planned.append(
                    {
                        "id": f"demo_call_{seq}",
                        "name": name,
                        "arguments": args,
                        "raw_arguments": json.dumps(args, ensure_ascii=False),
                    }
                )
                seq += 1

        # 精确缸号识别（如 G2606-001 / SB2607-001）
        lot_match = re.search(r"\b([A-Za-z]{1,4}\d{4}-\d{3}(?:-\d+)?)\b", q)
        if lot_match:
            add_call("query_dye_lots", {"lot_no": lot_match.group(1).upper()})

        # 1) 预警 / 晨报 / 异常总览
        if any(k in q for k in ("预警", "风险", "异常", "晨报", "概况", "今天", "待办", "超期", "巡检")):
            add_call("get_alerts_summary", {})

        # 2) 客户应收 / 欠款
        if any(k in q for k in ("应收", "欠款", "欠我们", "谁欠", "催款", "回款", "客户往来")):
            args = {"only_unpaid": True, "limit": 10}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("get_customer_reconciliation", args)

        # 3) 供应商 / 加工厂应付
        if any(k in q for k in ("应付", "我们欠", "欠染厂", "欠供应商", "欠加工厂", "染费", "加工费")):
            args = {"only_unpaid": True, "limit": 10}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("get_payable_reconciliation", args)

        # 4) 往来对账单
        if any(k in q for k in ("对账单", "往来明细", "对账明细")):
            # 尝试从已知单位名称中匹配（从 context_meta.known_partners）
            partners = context_meta.get("known_partners") or []
            matched_p = None
            for p in partners:
                pname = p.get("name") or ""
                if pname and pname in q:
                    matched_p = p
                    break
            if matched_p:
                ptype = "customer" if matched_p.get("category") == "customer" else "payable"
                args = {"partner_name": matched_p["name"], "partner_type": ptype}
                if year:
                    args["year"] = year
                if month:
                    args["month"] = month
                add_call("get_partner_statement", args)

        # 5) 缸号 / 损耗 / 染厂 / 后整
        if not lot_match and any(k in q for k in ("缸", "损耗", "理赔", "染厂", "在制", "后整", "投坯")):
            args = {"limit": 15}
            if any(k in q for k in ("高损耗", "超耗", "超标", "理赔")):
                args["only_unclaimed_high_loss"] = True
            elif "在制" in q:
                args["status"] = "在制"
            elif "后整" in q:
                args["status"] = "后整中"
            add_call("query_dye_lots", args)

        # 6) 库存 / 白坯 / 仓库
        if any(k in q for k in ("库存", "白坯", "主库", "仓库", "余量", "现货", "压货", "缺料", "积压")):
            args = {"limit": 15}
            if "白坯" in q:
                args["item_type"] = "白坯"
            add_call("query_inventory", args)

        # 7) 销售单 / 待发货
        if any(k in q for k in ("销售", "出库", "待发", "发货", "订单")):
            args = {"limit": 15}
            if "待发" in q:
                args["status"] = "待发货"
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("query_sales_orders", args)

        # 8) 利润与提成
        if asks_profit:
            args = {}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            for sp in context_meta.get("known_salespersons") or []:
                if sp and sp in q:
                    args["salesperson"] = sp
                    break
            add_call("get_profit_report", args)

        # 若未命中具体关键词，但提到了某个往来单位名称，自动拉往来明细
        if not planned:
            for p in context_meta.get("known_partners") or []:
                pname = p.get("name") or ""
                if pname and pname in q:
                    ptype = "customer" if p.get("category") == "customer" else "payable"
                    add_call("get_partner_statement", {"partner_name": pname, "partner_type": ptype})
                    break

        # 兜底：展示预警 + 库存概览
        if not planned:
            add_call("get_alerts_summary", {})

        return {
            "content": "",
            "tool_calls": planned,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "model": "local-demo-router",
            "provider": "demo",
        }

    # ---------- 第 2 轮：把真实工具返回的数据整理成易读中文简报 ----------
    sections = []
    for tm in tool_msgs:
        tname = tm.get("name") or ""
        try:
            res = json.loads(tm.get("content") or "{}")
        except Exception:
            res = {}

        if res.get("ok") is False:
            sections.append(f"- ⚠️ **{tname}**：{res.get('error') or '查询失败'}")
            continue

        if tname == "get_alerts_summary":
            tot = res.get("total_count", 0)
            dye = res.get("dye_alerts") or {}
            rec = res.get("reconciliation_alerts") or {}
            inv = res.get("inventory_alerts") or {}
            lines = [f"### 经营预警总览（共 **{tot}** 项）"]
            if dye.get("count"):
                lines.append(
                    f"- **染厂/缸号异常（{dye['count']} 项）**：高损耗待理赔 {dye.get('high_loss_count', 0)} 缸、在制超期 {dye.get('overdue_count', 0)} 缸、异常标记 {dye.get('marked_issue_count', 0)} 缸。"
                )
                for it in (dye.get("items") or [])[:4]:
                    lines.append(
                        f"  - 缸号 `{it.get('lot_no')}`（{it.get('fabric_name')} {it.get('color')} · {it.get('dye_house_name') or '直采'}）：{it.get('reason')}"
                    )
            else:
                lines.append("- **染厂/缸号异常**：暂无异常。")

            top_ar = rec.get("top_receivables") or []
            if top_ar:
                ar_str = "；".join(f"{r['partner_name']} {_fmt_money(r['unpaid_amount'])}" for r in top_ar[:3])
                lines.append(
                    f"- **应收欠款 Top3（总未收 {_fmt_money(rec.get('receivable_total'))}，共 {rec.get('receivable_count', len(top_ar))} 家）**：{ar_str}"
                )
            else:
                lines.append("- **应收欠款**：暂无未结应收。")
            top_ap = rec.get("top_payables") or []
            if top_ap:
                ap_str = "；".join(f"{r['partner_name']} {_fmt_money(r['unpaid_amount'])}" for r in top_ap[:3])
                lines.append(
                    f"- **应付未结 Top3（总未付 {_fmt_money(rec.get('payable_total'))}，共 {rec.get('payable_count', len(top_ap))} 家）**：{ap_str}"
                )
            else:
                lines.append("- **应付未结**：暂无未结应付。")
            if inv.get("count"):
                lines.append(
                    f"- **库存/欠料提醒（{inv['count']} 项）**：负库存 {inv.get('negative_stock_count', 0)} 项、待发欠料 {inv.get('pending_shortage_count', 0)} 项、低库存 {inv.get('low_stock_count', 0)} 项、积压 {inv.get('stagnant_stock_count', 0)} 项。"
                )
                for it in (inv.get("items") or [])[:3]:
                    lines.append(
                        f"  - `{it.get('ref_no')}` {it.get('fabric_name')} {it.get('color') or ''}：{it.get('reason')}"
                    )
            else:
                lines.append("- **库存/欠料提醒**：暂无异常。")
            sections.append("\n".join(lines))

        elif tname == "get_customer_reconciliation":
            rows = res.get("rows") or []
            total_unpaid = res.get("total_unpaid", 0)
            lines = [f"### 客户应收汇总（未收合计 **{_fmt_money(total_unpaid)}**，共 {res.get('matched_count', len(rows))} 家）"]
            for r in rows[:8]:
                sp = f" · 业务员:{r['salesperson']}" if r.get("salesperson") else ""
                lines.append(
                    f"- **{r['partner_name']}**{sp}：未收 **{_fmt_money(r.get('unpaid_amount'))}**（累计出库 {_fmt_money(r.get('total_amount'))}，已收 {_fmt_money(r.get('paid_amount'))}）"
                )
            if not rows:
                lines.append("- 当前筛选条件下没有未结应收客户。")
            sections.append("\n".join(lines))

        elif tname == "get_payable_reconciliation":
            rows = res.get("rows") or []
            total_unpaid = res.get("total_unpaid", 0)
            lines = [f"### 供应商 / 加工厂应付汇总（未付合计 **{_fmt_money(total_unpaid)}**，共 {res.get('matched_count', len(rows))} 家）"]
            for r in rows[:8]:
                lines.append(
                    f"- **{r['partner_name']}**（{r.get('sub_type') or '-'}）：未付 **{_fmt_money(r.get('unpaid_amount'))}**（累计发生 {_fmt_money(r.get('total_amount'))}，已付 {_fmt_money(r.get('paid_amount'))}）"
                )
            if not rows:
                lines.append("- 当前筛选条件下没有未结应付单位。")
            sections.append("\n".join(lines))

        elif tname == "get_partner_statement":
            pname = res.get("partner_name") or ""
            entries = res.get("entries") or []
            lines = [
                f"### 往来明细对账单 · {pname}",
                f"- 期初结欠：{_fmt_money(res.get('opening_balance'))} ｜ 本期发生：{_fmt_money(res.get('total_debit'))} ｜ 本期已结：{_fmt_money(res.get('total_credit'))} ｜ **期末结欠：{_fmt_money(res.get('ending_balance'))}**",
            ]
            for e in entries[-6:]:
                amt = f"发生 {_fmt_money(e.get('debit'))}" if float(e.get("debit") or 0) else f"收/付 {_fmt_money(e.get('credit'))}"
                lines.append(
                    f"  - {e.get('date')} `{e.get('bill_no')}` {e.get('kind')} {e.get('fabric_name') or ''} {amt}（结欠 {_fmt_money(e.get('balance'))}）"
                )
            sections.append("\n".join(lines))

        elif tname == "query_dye_lots":
            lots = res.get("lots") or []
            lines = [f"### 缸号与工序查询（命中 **{res.get('total_matched', len(lots))}** 缸）"]
            for dl in lots[:8]:
                loss_txt = f"损耗 {dl.get('loss_rate', 0)}%" if float(dl.get("finished_meters") or 0) > 0 else "尚未出缸"
                claim_txt = f" / 已理赔 {_fmt_money(dl.get('claim_amount'))}" if float(dl.get("claim_amount") or 0) > 0 else ""
                lines.append(
                    f"- `{dl['lot_no']}` **{dl['fabric_name']} {dl.get('color') or ''}**（{dl.get('status')} · {dl.get('warehouse_name')}）："
                    f"投坯 {_fmt_num(dl.get('grey_meters'))}米，可用结存 **{_fmt_num(dl.get('stock_meters'))}米**，单米成本 {_fmt_money(dl.get('unit_cost'))}，{loss_txt}{claim_txt}"
                )
            if not lots:
                lines.append("- 未找到符合条件的缸号记录。")
            sections.append("\n".join(lines))

        elif tname == "query_inventory":
            st = res.get("stage_totals") or {}
            items = res.get("items") or []
            lines = [
                "### 全库与白坯库存概览",
                f"- **白坯在库**：{_fmt_num(st.get('grey_meters'))}米（{_fmt_money(st.get('grey_amount'))}）",
                f"- **染厂仓**：{_fmt_num(st.get('dye_wh_meters'))}米（{_fmt_money(st.get('dye_wh_amount'))}） ｜ **后整仓**：{_fmt_num(st.get('finish_wh_meters'))}米（{_fmt_money(st.get('finish_wh_amount'))}） ｜ **主库成品**：{_fmt_num(st.get('main_finished_meters'))}米（{_fmt_money(st.get('main_finished_amount'))}）",
            ]
            for it in items[:6]:
                lines.append(
                    f"  - [{it.get('item_type')}] `{it.get('ref_no')}` {it.get('fabric_name')} {it.get('color') or ''}：{_fmt_num(it.get('stock_meters'))}米（{it.get('warehouse_name')} · {it.get('stage_label')}）"
                )
            sections.append("\n".join(lines))

        elif tname == "query_sales_orders":
            orders = res.get("orders") or []
            lines = [
                f"### 销售单查询（命中 **{res.get('total_matched', len(orders))}** 单，合计金额 **{_fmt_money(res.get('total_amount'))}**）"
            ]
            for o in orders[:8]:
                short_txt = " ⚠️欠料" if o.get("has_shortage") else ""
                lines.append(
                    f"- {o.get('date')} `{o.get('bill_no')}` **{o.get('customer_name')}**（{o.get('status')}{short_txt}）：{_fmt_num(o.get('total_meters'))}米，金额 {_fmt_money(o.get('total_amount'))}"
                )
            if not orders:
                lines.append("- 未找到符合条件的销售单。")
            sections.append("\n".join(lines))

        elif tname == "get_profit_report":
            sps = res.get("by_salesperson") or []
            summary = res.get("summary") or {}
            lines = [
                f"### 业务利润与提成汇总（销售 **{_fmt_money(summary.get('sales'))}**，毛利 **{_fmt_money(summary.get('gross_profit'))}**，毛利率 **{summary.get('margin', 0)}%**，提成 **{_fmt_money(summary.get('commission'))}**）"
            ]
            for s in sps[:8]:
                lines.append(
                    f"- **{s['salesperson']}**：{s['order_count']}单 / 销售 {_fmt_money(s['sales'])} / 毛利 **{_fmt_money(s['gross_profit'])}**（{s['margin']}%） / 提成 {_fmt_money(s['commission'])}"
                )
            if not sps:
                lines.append("- 当前账期内暂无已出库销售利润记录。")
            sections.append("\n".join(lines))

    body = "\n\n".join(sections) if sections else "已为您完成查询，暂无相关记录。"
    body += "\n\n> 当前处于**本地体验模式（免 API Key）**，以上数字均实时取自系统真实账本。前往「设置 → 账务助手」填入 DeepSeek 或通义千问 API Key 后，即可解锁任意复杂追问与跨表深度归因。"
    return {
        "content": body,
        "tool_calls": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "model": "local-demo-router",
        "provider": "demo",
    }
