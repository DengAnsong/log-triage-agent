"""批量评测：跑 eval/cases.jsonl，算准确率并生成报告。

用法:
    python eval/run_eval.py                 # 跑全部
    python eval/run_eval.py --limit 5       # 只跑前 5 条（省钱）
    python eval/run_eval.py --quiet         # 不打印每条明细

产出:
    终端汇总 + eval/report_YYYYmmdd_HHMM.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.client import LLMClient  # noqa: E402
from agent.console import soften_stdout  # noqa: E402
from agent.loop import Agent  # noqa: E402
from agent.tools import ToolBox  # noqa: E402
from run import load_dotenv  # noqa: E402

soften_stdout()

CASES = ROOT / "eval" / "cases.jsonl"


def load_cases(path: Path, limit: int | None = None) -> list[dict]:
    cases = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            cases.append(json.loads(line))
    return cases[:limit] if limit else cases


def evidence_hit(expected: list[str], result: dict) -> bool:
    """期望证据是否出现在 Agent 给出的证据或结论里（任一命中即可）。"""
    if not expected:
        return True
    haystack = " ".join(
        str(x) for x in [result.get("evidence", ""), result.get("fix", ""), result.get("raw", "")]
    ).lower()
    return any(key.lower() in haystack for key in expected)


def main() -> int:
    parser = argparse.ArgumentParser(description="Log triage agent evaluation")
    parser.add_argument("--cases", default=str(CASES))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--model", default=None)
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    cases = load_cases(Path(args.cases), args.limit)
    if not cases:
        print("没有用例可跑")
        return 1

    client = LLMClient(model=args.model)
    toolbox = ToolBox(log_dir=ROOT / "data" / "logs", issues_path=ROOT / "data" / "issues.json")
    agent = Agent(client=client, toolbox=toolbox, max_steps=8, verbose=False)

    rows: list[dict] = []
    started = time.time()

    for idx, case in enumerate(cases, 1):
        cid = case["id"]
        print(f"[{idx}/{len(cases)}] {cid}  {case['symptom'][:28]}...", flush=True)
        t0 = time.time()
        p_before = client.usage.prompt_tokens
        c_before = client.usage.completion_tokens
        try:
            result = agent.run(case["symptom"])
            err = None
        except Exception as exc:  # noqa: BLE001 - 评测要容错，单条失败不能中断整批
            result = {"code": "ERROR", "evidence": "", "fix": "", "steps": 0, "raw": str(exc)}
            err = f"{type(exc).__name__}: {exc}"

        # client.usage 是累计值，这里取本次增量
        d_prompt = client.usage.prompt_tokens - p_before
        d_completion = client.usage.completion_tokens - c_before

        ok = result.get("code") == case["expect_code"]
        hit = evidence_hit(case.get("expect_evidence", []), result)
        rows.append({
            "id": cid,
            "difficulty": case.get("difficulty", "?"),
            "symptom": case["symptom"],
            "expect": case["expect_code"],
            "got": result.get("code"),
            "ok": ok,
            "evidence_hit": hit,
            "evidence": result.get("evidence", ""),
            "steps": result.get("steps", 0),
            "prompt_tokens": d_prompt,
            "completion_tokens": d_completion,
            "seconds": round(time.time() - t0, 1),
            "error": err,
        })

        if not args.quiet:
            mark = "PASS" if ok else "FAIL"
            print(f"      {mark}  expect={case['expect_code']:<22} got={result.get('code')}  "
                  f"evidence={'Y' if hit else 'N'}  steps={result.get('steps')}  {rows[-1]['seconds']}s")

    elapsed = time.time() - started
    total = len(rows)
    correct = sum(1 for r in rows if r["ok"])
    ev_ok = sum(1 for r in rows if r["evidence_hit"])
    p_tok = sum(r["prompt_tokens"] for r in rows)
    c_tok = sum(r["completion_tokens"] for r in rows)
    cost = p_tok / 1_000_000 * 2 + c_tok / 1_000_000 * 8  # 与 agent/client.py 的粗算口径一致

    by_diff = defaultdict(lambda: [0, 0])
    for r in rows:
        by_diff[r["difficulty"]][1] += 1
        if r["ok"]:
            by_diff[r["difficulty"]][0] += 1

    wrong_pairs = Counter((r["expect"], r["got"]) for r in rows if not r["ok"])

    print("\n" + "=" * 62)
    print(f"用例 {total}   准确率 {correct}/{total} = {correct / total:.1%}   "
          f"证据命中 {ev_ok}/{total} = {ev_ok / total:.1%}")
    print(f"平均步数 {sum(r['steps'] for r in rows) / total:.1f}   耗时 {elapsed:.0f}s   "
          f"tokens in/out = {p_tok}/{c_tok}   估算成本 {cost:.3f} 元")
    for d in ("easy", "medium", "hard"):
        if d in by_diff:
            ok, n = by_diff[d]
            print(f"  {d:<6} {ok}/{n} = {ok / n:.0%}")
    if wrong_pairs:
        print("  错误分布:")
        for (exp, got), n in wrong_pairs.most_common():
            print(f"    {exp} -> {got}  x{n}")

    report = ROOT / "eval" / f"report_{datetime.now():%Y%m%d_%H%M}.md"
    write_report(report, rows, correct, ev_ok, p_tok, c_tok, cost, elapsed, by_diff)
    print(f"\n报告已写入 {report}")
    return 0


def write_report(path: Path, rows: list[dict], correct: int, ev_ok: int,
                 p_tok: int, c_tok: int, cost: float, elapsed: float, by_diff: dict) -> None:
    total = len(rows)
    lines = [
        f"# 评测报告 {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"- 用例数：{total}",
        f"- 准确率：**{correct}/{total} = {correct / total:.1%}**",
        f"- 证据命中率：{ev_ok}/{total} = {ev_ok / total:.1%}",
        f"- 平均步数：{sum(r['steps'] for r in rows) / total:.1f}",
        f"- tokens：输入 {p_tok} / 输出 {c_tok}",
        f"- 估算成本：{cost:.3f} 元",
        f"- 总耗时：{elapsed:.0f}s",
        "",
        "| 难度 | 正确/总数 | 准确率 |",
        "| --- | --- | --- |",
    ]
    for d in ("easy", "medium", "hard"):
        if d in by_diff:
            ok, n = by_diff[d]
            lines.append(f"| {d} | {ok}/{n} | {ok / n:.0%} |")

    lines += ["", "## 明细", "", "| ID | 难度 | 期望 | 实际 | 结果 | 证据 | 步数 | 耗时 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['difficulty']} | {r['expect']} | {r['got']} | "
            f"{'PASS' if r['ok'] else 'FAIL'} | {'Y' if r['evidence_hit'] else 'N'} | {r['steps']} | {r['seconds']}s |"
        )

    fails = [r for r in rows if not r["ok"]]
    if fails:
        lines += ["", "## 失败分析（面试就讲这些）", ""]
        for r in fails:
            lines.append(f"### {r['id']} {r['symptom']}")
            lines.append(f"- 期望 `{r['expect']}`，实际 `{r['got']}`")
            lines.append(f"- 它的证据：{r['evidence'][:300]}")
            if r["error"]:
                lines.append(f"- 报错：{r['error']}")
            lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
