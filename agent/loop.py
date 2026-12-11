"""Agent 主循环：调用模型 → 执行工具 → 把结果塞回去 → 再来一轮。

全部逻辑就一个 while，看懂它你就看懂了 90% 的 Agent 框架在干什么。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .client import LLMClient
from .console import TOOL_ICONS, soften_stdout
from .tools import TOOL_SPECS, ToolBox

soften_stdout()

SYSTEM_PROMPT = """你是日志排障助手。用户会给你一段故障现象，你要通过查日志定位根因。

工作方式：
1. 先想清楚「哪个服务、什么关键词」可能和现象相关，再调用 search_logs 检索。
2. 命中行只是线索，必要时用 read_log 看前后上下文再判断。
3. 拿不准就去 search_knowledge 查已知问题库。
4. 证据足够后，调用 submit_diagnosis 提交结论：code 只能取 taxonomy 里的值，evidence 必须引用具体文件名和行号。

规则：
- 不要臆测。没有日志证据支撑的结论一律不成立。
- 每次只调用一个工具，看到结果再决定下一步。
- 最多调查 8 步；如果用 3 步还没任何线索，换个关键词或换服务，不要重复同样的检索。
- 日志里可能同时存在多个异常，只报告与「用户描述的现象」直接相关的那一个。
"""

_FALLBACK_HINT = """可用的故障类型（code，只能取下列值）：
- GATEWAY_UPSTREAM_DOWN / CODE_REGRESSION / CONN_POOL_EXHAUSTED /
  DB_TOO_MANY_CONNECTIONS / OOM_KILLED / JOB_STUCK_NO_WORKER /
  DUPLICATE_CONSUME / DISK_FULL / AUTH_TOKEN_INVALID / UNKNOWN
"""


def _load_taxonomy_hint() -> str:
    """从 data/taxonomy.json 生成提示词，保证「模型看到的分类」与「评测用的分类」是同一份。"""
    path = Path(__file__).resolve().parent.parent / "data" / "taxonomy.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("codes") or {}
        if not items:
            return _FALLBACK_HINT
        lines = ["可用的故障类型（code 只能取下列值，不要自造）："]
        for code, info in items.items():
            lines.append(f"- {code}：{info.get('label', '')}——{info.get('desc', '')}")
        return "\n".join(lines)
    except (OSError, json.JSONDecodeError):
        return _FALLBACK_HINT

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


class Agent:
    def __init__(
        self,
        client: LLMClient,
        toolbox: ToolBox,
        max_steps: int = 8,
        trace_dir: Path | None = None,
        verbose: bool = True,
    ) -> None:
        self.client = client
        self.toolbox = toolbox
        self.max_steps = max_steps
        self.trace_dir = Path(trace_dir) if trace_dir else None
        self.verbose = verbose
        self.trace: list[dict] = []

    # ---------- 对外入口 ----------
    def run(self, symptom: str) -> dict:
        self.toolbox.diagnosis = None
        self.trace = []
        self._log(f"\n【现象】{symptom}")

        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT + "\n" + _load_taxonomy_hint()},
            {"role": "user", "content": symptom},
        ]
        nudged = False
        stop_reason = "max_steps"

        for step in range(1, self.max_steps + 1):
            resp = self.client.chat(messages, tools=TOOL_SPECS)
            message = resp["choices"][0]["message"]
            tool_calls = message.get("tool_calls") or []

            # 把 assistant 消息原样放回历史（含 tool_calls，否则下一轮上下文不合法）
            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    **({"tool_calls": tool_calls} if tool_calls else {}),
                }
            )

            if not tool_calls:
                parsed = self._parse_json(message.get("content") or "")
                if parsed:
                    self.toolbox.diagnosis = parsed
                    stop_reason = "model_returned_json"
                    break
                if nudged:
                    stop_reason = "no_tool_call"
                    break
                messages.append(
                    {
                        "role": "user",
                        "content": "请继续用工具排查；如果证据已经足够，请调用 submit_diagnosis 提交结论。",
                    }
                )
                nudged = True
                continue

            finished = False
            for call in tool_calls:
                name = call["function"]["name"]
                args = self._parse_args(call["function"].get("arguments"))
                result = self.toolbox.dispatch(name, args)
                self._record(step, name, args, result)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", ""),
                        "content": result,
                    }
                )
                if name == "submit_diagnosis" and self.toolbox.diagnosis:
                    finished = True
                    stop_reason = "submitted"
            if finished:
                break
        else:
            stop_reason = "max_steps"

        diagnosis = self.toolbox.diagnosis or {
            "code": "UNKNOWN",
            "evidence": "未能在限定步数内定位",
            "fix": "建议人工介入",
        }
        return {
            "symptom": symptom,
            "code": diagnosis.get("code") or "UNKNOWN",
            "evidence": diagnosis.get("evidence", ""),
            "fix": diagnosis.get("fix", ""),
            "steps": len(self.trace),
            "stop_reason": stop_reason,
            "usage": {
                "prompt": self.client.usage.prompt_tokens,
                "completion": self.client.usage.completion_tokens,
                "calls": self.client.usage.calls,
            },
            "trace": self.trace,
        }

    # ---------- 内部 ----------
    def _record(self, step: int, name: str, args: dict, result: str) -> None:
        entry = {
            "step": step,
            "tool": name,
            "args": args,
            "result_chars": len(result),
            "result_preview": result.replace("\n", " ⏎ ")[:240],
            "ts": time.strftime("%H:%M:%S"),
        }
        self.trace.append(entry)
        arrow = TOOL_ICONS.get(name, TOOL_ICONS.get("submit_diagnosis", "*"))
        arg_text = ", ".join(f"{k}={v}" for k, v in args.items())
        self._log(f"  {step:>2}. {arrow} {name}({arg_text})")
        first = (result.splitlines() or [""])[0]
        self._log(f"      → {first[:120]}")
        if self.trace_dir:
            self._append_trace(entry)

    def _append_trace(self, entry: dict) -> None:
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        path = self.trace_dir / f"{time.strftime('%Y%m%d')}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _parse_args(raw: str | None) -> dict:
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # 有些模型会把参数写成带注释/换行的 JSON，宽松解析一次
            try:
                return json.loads(raw, strict=False)
            except json.JSONDecodeError:
                return {"_raw": raw}

    @staticmethod
    def _parse_json(text: str) -> dict | None:
        match = _JSON_BLOCK.search(text)
        if not match:
            return None
        try:
            data = json.loads(match.group(0), strict=False)
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict) and ("code" in data or "根因" in data):
            return {
                "code": str(data.get("code") or data.get("根因") or "UNKNOWN").upper(),
                "evidence": str(data.get("evidence") or ""),
                "fix": str(data.get("fix") or ""),
            }
        return None

    def _log(self, text: str) -> None:
        if self.verbose:
            print(text, flush=True)
