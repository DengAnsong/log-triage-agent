"""命令行入口。

用法:
    python run.py "订单创建接口大量 502，从 10:05 开始"
    python run.py --file case.txt
    python run.py --json "任务一直 pending"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from agent.client import LLMClient, LLMError  # noqa: E402
from agent.console import soften_stdout  # noqa: E402
from agent.loop import Agent  # noqa: E402
from agent.tools import ToolBox  # noqa: E402

soften_stdout()


def load_dotenv(path: Path) -> None:
    """极简 .env 读取：KEY=VALUE，忽略注释与空行。不覆盖已有的环境变量。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        os.environ.setdefault(key, value)


def main() -> int:
    parser = argparse.ArgumentParser(description="日志排障 Agent")
    parser.add_argument("symptom", nargs="*", help="故障现象描述")
    parser.add_argument("--file", help="从文件读取故障现象")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")
    parser.add_argument("--steps", type=int, default=8, help="最大调查步数，默认 8")
    parser.add_argument("--quiet", action="store_true", help="不打印推理过程")
    parser.add_argument("--model", help="覆盖 .env 里的模型名")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")

    symptom = " ".join(args.symptom).strip()
    if args.file:
        symptom = Path(args.file).read_text(encoding="utf-8").strip()
    if not symptom:
        parser.error("请给出故障现象，或使用 --file")

    try:
        client = LLMClient(model=args.model)
    except LLMError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2

    toolbox = ToolBox(log_dir=ROOT / "data" / "logs", issues_path=ROOT / "data" / "issues.json")
    agent = Agent(
        client=client,
        toolbox=toolbox,
        max_steps=args.steps,
        trace_dir=ROOT / "traces",
        verbose=not args.json and not args.quiet,
    )

    try:
        result = agent.run(symptom)
    except LLMError as exc:
        print(f"[调用失败] {exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print("\n" + "=" * 60)
    print(f"结论类型 : {result['code']}")
    print(f"证据     : {result['evidence']}")
    print(f"处置建议 : {result['fix']}")
    print(f"调查步数 : {result['steps']}（{result['stop_reason']}）")
    usage = result["usage"]
    print(f"token    : 输入 {usage['prompt']} / 输出 {usage['completion']} / 调用 {usage['calls']} 次")
    print(f"成本估算 : 约 {usage['prompt'] / 1e6 * 2 + usage['completion'] / 1e6 * 8:.4f} 元")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
