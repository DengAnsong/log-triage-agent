"""给模型用的四个工具。

三个"调查工具"（查日志、读日志、查知识库）+ 一个"收尾工具"（提交诊断结论）。
收尾用工具而不是让模型自由输出 JSON，是为了让最终结果**结构可控**、评测能直接对字段。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

MAX_TOOL_CHARS = 6000


def _clip(text: str, limit: int = MAX_TOOL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[已截断，共 {len(text)} 字符，请缩小检索范围]"


def _as_list(value) -> list[str]:
    """知识库里的「现象」可能写成字符串也可能写成数组，统一成列表。"""
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


TOOL_SPECS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_logs",
            "description": (
                "在所有日志文件里按正则做逐行检索，返回命中行（含文件名与行号）。"
                "适合先用关键词缩小范围，例如 error、timeout、OOM、502。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "正则表达式，大小写不敏感"},
                    "glob": {"type": "string", "description": "文件名通配，默认 *.log"},
                    "limit": {"type": "integer", "description": "最多返回多少行，默认 40，上限 100"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_log",
            "description": "读取某个日志文件的指定区间，用来查看命中行前后的上下文。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对日志目录的文件名，如 svc-order.log"},
                    "start": {"type": "integer", "description": "起始行号，从 1 开始"},
                    "lines": {"type": "integer", "description": "读取行数，默认 40，上限 200"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "在已知问题库里做关键词检索，返回可能匹配的历史故障条目（含现象、原因、处置）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，空格分隔多个词"},
                    "limit": {"type": "integer", "description": "返回条数，默认 3"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_diagnosis",
            "description": (
                "提交最终诊断结论。只有当你已经拿到足够证据时才调用，调用即结束本次排查。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "故障类型代码，必须取自 taxonomy 列表",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "支撑结论的日志证据，引用文件名与行号",
                    },
                    "fix": {"type": "string", "description": "建议的处置动作，一到两句话"},
                },
                "required": ["code", "evidence", "fix"],
            },
        },
    },
]


class ToolBox:
    def __init__(self, log_dir: Path, issues_path: Path) -> None:
        self.log_dir = Path(log_dir)
        self.issues = json.loads(Path(issues_path).read_text(encoding="utf-8"))
        self.diagnosis: dict | None = None

    # ---------- 调度 ----------
    def dispatch(self, name: str, args: dict) -> str:
        try:
            if name == "search_logs":
                return self.search_logs(**args)
            if name == "read_log":
                return self.read_log(**args)
            if name == "search_knowledge":
                return self.search_knowledge(**args)
            if name == "submit_diagnosis":
                return self.submit_diagnosis(**args)
            return f"未知工具: {name}"
        except TypeError as exc:
            return f"参数不匹配: {exc}"
        except Exception as exc:  # 工具报错要回灌给模型，让它自己纠错
            return f"工具执行失败: {type(exc).__name__}: {exc}"

    # ---------- 调查工具 ----------
    def search_logs(self, pattern: str, glob: str = "*.log", limit: int = 40) -> str:
        limit = max(1, min(int(limit or 40), 100))
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            return f"正则写错了: {exc}"

        hits: list[str] = []
        for path in sorted(self.log_dir.glob(glob or "*.log")):
            if not path.is_file():
                continue
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, start=1):
                    if regex.search(line):
                        hits.append(f"{path.name}:{lineno}: {line.rstrip()}")
                        if len(hits) >= limit:
                            return _clip("\n".join(hits) + f"\n[已达上限 {limit} 条，可换更精确的关键词]")
        if not hits:
            return f"没有匹配 {pattern!r} 的行。换个关键词，或确认是否在其它服务日志里。"
        return _clip("\n".join(hits))

    def read_log(self, path: str, start: int = 1, lines: int = 40) -> str:
        target = (self.log_dir / path).resolve()
        if self.log_dir.resolve() not in target.parents:
            return "只能读取日志目录下的文件。"
        if not target.exists():
            available = ", ".join(p.name for p in sorted(self.log_dir.glob("*.log")))
            return f"文件不存在: {path}。可用文件: {available}"

        start = max(1, int(start or 1))
        lines = max(1, min(int(lines or 40), 200))
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            all_lines = fh.readlines()

        window = all_lines[start - 1 : start - 1 + lines]
        head = f"{target.name} 第 {start}-{start + len(window) - 1} 行 / 共 {len(all_lines)} 行"
        body = "".join(f"{start + i}: {ln}" for i, ln in enumerate(window))
        return _clip(head + "\n" + body)

    def search_knowledge(self, query: str, limit: int = 3) -> str:
        terms = [t.lower() for t in re.split(r"\s+", query.strip()) if t]
        scored = []
        for item in self.issues:
            symptoms = _as_list(item.get("symptoms") or item.get("symptom"))
            blob = " ".join(
                [item.get("title", ""), " ".join(symptoms), item.get("cause", "")]
                + item.get("keywords", [])
            ).lower()
            score = sum(blob.count(t) for t in terms)
            if score:
                scored.append((score, item))

        if not scored:
            return f"知识库里没有与 {query!r} 相关的条目。"

        scored.sort(key=lambda x: -x[0])
        out = []
        for _, item in scored[: max(1, min(int(limit or 3), 10))]:
            symptoms = _as_list(item.get("symptoms") or item.get("symptom"))
            out.append(
                f"[{item['id']}] {item['title']}\n"
                f"  现象: {'；'.join(symptoms)}\n"
                f"  原因: {item['cause']}\n"
                f"  处置: {item['fix']}"
            )
        return _clip("\n\n".join(out))

    # ---------- 收尾工具 ----------
    def submit_diagnosis(self, code: str, evidence: str, fix: str) -> str:
        self.diagnosis = {
            "code": (code or "").strip().upper(),
            "evidence": (evidence or "").strip(),
            "fix": (fix or "").strip(),
        }
        return "诊断已记录，排查结束。"
