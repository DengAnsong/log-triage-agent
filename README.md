# log-triage-agent

一个**手写**的日志排障 Agent：给它一句故障现象（「下单一直 502」「任务一直排队」），它会自己去翻日志、查已知问题库，最后给出结构化的归因结论 + 证据 + 处置建议。

用来做两件事：

1. **练习**：把「LLM 应用」从调 API 推进到真正的 Agent 循环（工具调用 → 观察 → 再决策 → 收敛）。
2. **面试作品**：带评测集的 Agent 项目，能说清「准确率多少、为什么错、怎么改上去的」。

> 全部代码不依赖任何 Agent 框架，核心循环约 200 行。数据全部是**合成的**，不含任何公司业务代码或真实日志。

---

## 为什么不用 LangChain

这个项目刻意只用 `httpx` + 标准库：

- Agent 的本质就是 `while`：调模型 → 有 `tool_calls` 就执行 → 结果塞回 `messages` → 再调，直到模型提交结论或超步数。
- 手写一遍，你才知道框架替你做了什么（消息格式、工具 schema 校验、循环终止、错误回灌）。
- 面试问「Agent 怎么实现的」，你能白板画出来。

---

## 架构

```
             ┌──────────────────────────────────────────┐
   现象 ───▶ │  Agent Loop (agent/loop.py)               │
             │                                          │
             │  1. chat(messages, tools)                │
             │  2. 有 tool_calls ? 执行 : 结束           │
             │  3. 结果作为 role=tool 塞回上下文         │
             │  4. 最多 8 步，超了给 UNKNOWN             │
             └───────────────┬──────────────────────────┘
                             │
        ┌────────────────────┼─────────────────────┐
        ▼                    ▼                     ▼
  search_logs          read_log          search_knowledge
  (正则逐行检索)      (按行号看上下文)     (已知问题库)
        │                    │                     │
        └────────────────────┴─────────────────────┘
                             ▼
                    submit_diagnosis  ← 收尾工具
                    {code, evidence, fix}
```

**为什么把结论也做成工具**：让模型「调用 `submit_diagnosis`」而不是自由输出 JSON，字段就永远可控——评测能直接对 `code`，不用写容错解析器。

---

## 快速开始

> **Windows 注意**：如果你的 `python` 指向 Python 2.7（`python --version` 显示 2.7.x），
> 会报 `SyntaxError: Non-ASCII character ... no encoding declared`。
> 这不是代码问题，是 Python 2 的 PEP 263 报错——请用下面的虚拟环境方式，或 `py -3`。

```bash
# 0. 建虚拟环境（推荐，一次性的）
py -3 -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate

# 1. 装依赖（只有 httpx）
pip install -r requirements.txt

# 2. 配 key（复制模板后填自己的）
copy .env.example .env          # macOS/Linux: cp .env.example .env

# 3. 跑一题
python run.py "上午十点之后下单一直 502，页面提示服务不可用"
```

不想激活虚拟环境也可以直接用解释器：

```powershell
py -3 run.py "下单一直 502"
# 或
.\.venv\Scripts\python.exe run.py "下单一直 502"
```


输出示例：

```
【现象】上午十点之后下单一直 502，页面提示服务不可用
   1. 🔍 search_logs(pattern=502|Connection refused)
      → gateway-nginx.log:12: 2026-12-01T10:05:11 [warn] connect() failed (111: Connection refused)...
   2. 📄 read_log(path=svc-order.log, start=1, lines=40)
      → svc-order.log 第 1-40 行 / 共 45 行
   3. ✅ submit_diagnosis(code=GATEWAY_UPSTREAM_DOWN)

============================================================
结论类型 : GATEWAY_UPSTREAM_DOWN
证据     : gateway-nginx.log:12 connect() failed (111: Connection refused)；svc-order.log:10 Application shutdown completed
处置建议 : 后端进程已退出且未重新监听，先确认进程与端口，再验证健康检查
调查步数 : 3（submitted）
```

其他用法：

```bash
python run.py --json "任务一直 pending"        # 只输出 JSON，便于脚本消费
python run.py --quiet "..."                   # 不打印过程
python run.py --steps 12 "..."                # 放宽步数上限
python run.py --model deepseek-reasoner "..."  # 换模型
```

---

## 评测（这个项目的重点）

`eval/cases.jsonl` 有 21 条带标注的用例（easy / medium / hard），`eval/run_eval.py` 批量跑并出报告：

```bash
python eval/run_eval.py            # 全部
python eval/run_eval.py --limit 5  # 只跑 5 条，省钱
```

它会打印：

```
用例 21   准确率 15/21 = 71.4%   证据命中 18/21 = 85.7%
平均步数 3.4   耗时 96s   tokens in/out = 48210/3120   估算成本 0.121 元
  easy   8/9 = 89%
  medium 5/8 = 63%
  hard   2/4 = 50%
  错误分布:
    CONN_POOL_EXHAUSTED -> GATEWAY_UPSTREAM_DOWN  x2
```

并写出 `eval/report_YYYYmmdd_HHMM.md`，含逐条明细和**失败分析**（直接就是面试素材）。

### 怎么用这个评测集做「改进闭环」

1. 跑一次 → 记下基线（比如 71%）
2. 只改**一处**（改 system prompt / 改工具描述 / 加一个工具 / 改检索策略）
3. 再跑 → 看准确率变化，尤其是 hard 那几条
4. 写进 README：「基线 71% → 改动 X → 78%，hard 从 50% → 75%」

这个记录比任何「我做了个 Agent」都有说服力。

---

## 数据（全部合成）

| 文件 | 内容 | 对应的故障 |
| --- | --- | --- |
| `data/logs/gateway-nginx.log` | 网关 502、`Connection refused`、`no live upstreams` | 上游不可用 |
| `data/logs/svc-order.log` | 10:04 进程退出后 8080 被占改用 8081；14:20 连接池耗尽 | **两个故障塞在同一个文件里** |
| `data/logs/svc-payment.log` | 消息重投 + 无幂等键 → 同一单扣三次 | 重复消费 |
| `data/logs/job-scheduler.log` | worker 心跳丢失 → `no online worker`、backlog 增长 | 任务卡住 |
| `data/logs/job-worker.log` | `OutOfMemoryError` → `OOMKilled exit_code=137` | 内存溢出（是上一条的根因） |
| `data/logs/db-proxy.log` | `ERROR 1040 Too many connections` | 数据库连接打满 |
| `data/logs/svc-auth.log` | `invalid token signature`、`unknown kid`、401 突增 | 鉴权失败 |
| `data/logs/node-03.log` | `No space left on device`、`DiskPressure` | 磁盘写满 |

**故意设计的坑**：同一个 `svc-order.log` 里有 10:04（服务退出）和 14:20（连接池耗尽）两起无关故障。Agent 必须结合现象里的时间/关键词区分，不能见到第一个 ERROR 就下结论——这正是 `C06` 那条 hard 用例要考的。

`data/issues.json` 是已知问题库（9 条），`data/taxonomy.json` 是分类体系（10 个 code）。**提示词里的分类是从 taxonomy.json 动态生成的**，保证「模型看到的」和「评测用的」永远一致。

---

## 目录结构

```
log-triage-agent/
├─ agent/
│  ├─ client.py      # LLM 客户端（httpx，OpenAI 兼容，带 usage 统计）
│  ├─ tools.py       # 4 个工具 + 调度 + 错误回灌
│  └─ loop.py        # Agent 主循环（核心，200 行）
├─ data/
│  ├─ logs/*.log     # 合成日志
│  ├─ issues.json    # 已知问题库
│  └─ taxonomy.json  # 分类体系
├─ eval/
│  ├─ cases.jsonl    # 21 条标注用例
│  └─ run_eval.py    # 批量评测 + 报告
├─ run.py            # CLI
├─ requirements.txt
└─ .env.example
```

---

## 三天计划（如果你也想照着练）

- **Day 1**：把 `loop.py` 跑通，随便问一句，能看到它调工具、拿到结论。
- **Day 2**：跑 `python eval/run_eval.py`，看它错在哪。错的那几条，去改 prompt 或工具描述，别改代码逻辑。
- **Day 3**：量一次基线 → 改一处 → 再量，把两次数字写进 README。

---

## 常见问题

**`SyntaxError: Non-ASCII character '\xe6' in file ... but no encoding declared`**

你用的是 Python 2（PEP 263 才需要声明编码）。本项目要求 Python 3.10+：

```powershell
python --version        # 如果是 2.7.x，就是它
py -3 run.py "..."      # 用 Python 3 跑
```

**输出里出现 `?` 或方块**

程序会自动降级：终端编码不支持 emoji 时，`🔍` 会变成 `[search]` 这样的纯文本标记，
不会报错中断。如果中文本身乱码，执行 `chcp 65001` 切到 UTF-8 再跑。

**`KeyError: 'choices'` 或 `HTTP 401`**

key 无效或余额不足。先用 `curl` 验证一次：

```bash
curl https://api.deepseek.com/models -H "Authorization: Bearer $env:LLM_API_KEY"
```

---

## 已知局限（写出来比藏着好）

- **只支持 Python 的 `re` 语法**，不支持按时间范围过滤——时间判断靠模型自己看日志行里的时间戳，`C06` 这类题就是在这里翻车的。
- **没有分页**：日志超过 100 条命中就截断，模型得自己换更精确的关键词。
- **单进程单会话**，没有并发、没有缓存。
- **`CODE_REGRESSION` 分类没有对应样本**（日志里看不出「算错了」这种无异常的故障），留给你自己补一条日志 + 一条用例。
- 成本估算写死在 `client.py` 里，价格变了要手动改。

---

## 可以继续做的

1. 加 `list_logs` 工具（先看有哪些日志，再决定查哪个）
2. 加时间范围参数，支持 `search_logs(pattern, since="10:00", until="10:30")`
3. 把 `issues.json` 换成向量检索（这就是 RAG 的入口，几千条不用上向量库）
4. 失败自动归因：把 `eval/report_*.md` 里的失败用例聚类，看是同一类错误
5. 接 CI：每次改 prompt 自动跑评测，准确率掉了就红

---

## License

MIT
