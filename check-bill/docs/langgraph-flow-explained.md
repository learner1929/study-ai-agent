# 归因流程全解: 点击"归因"后, 后端到底发生了什么

> 读者画像: LangGraph 只看过 demo, 没用过 PostgresSaver。
> 目标: 读完能对着 `graph.py` 逐节点讲清流转, 并理解"为什么需要 LangGraph + PostgreSQL"。
> 对应代码: `checkbill/agent/graph.py`、`checkbill/api/routes.py`、`checkbill/agent/executor.py`。

---

## 0. 一句话总纲

**LangGraph 是"会暂停的状态机", PostgresSaver 是"把状态机的暂停现场存进 PG 的保险柜"。**
点击"归因" = 启动状态机; 中途 `interrupt()` = 保险柜存档; 点"通过/驳回" = 从保险柜读档续跑。

---

## 1. 先建立三个核心概念(够用就行)

### 1.1 State(状态): 一个共享字典

```python
class AttributionState(TypedDict):
    diff_id: int                 # 差错单 id(图的输入)
    thread_id: str               # 图会话 id(= diff-{id}, 一单一会话)
    diff: dict                   # 差错单快照(intake 填充)
    evidence: Annotated[list[str], operator.add]   # 证据链(追加式, 后讲)
    rejection: str | None        # 驳回原因(回流时用)
    report: dict | None          # 归因报告(propose 填充)
    approval: dict | None        # 审批决策(approval 填充)
```

把 State 理解为**一张所有节点共用的白板**: intake 写 `diff`, investigate 一路追加 `evidence`, propose 写 `report`, approval 写 `approval`。每个节点读白板 → 干活 → 往白板写回自己负责的键。LangGraph 负责白板在节点间传递, **并在每步之后把白板内容存进 PG(checkpoint)**。

`Annotated[list[str], operator.add]` 的含义: 这个字段是**追加式**的——节点返回 `{"evidence": ["A"]}` 时, 框架不是覆盖而是把 `["A"]` 拼接到已有列表后面。普通字段(如 `report`)则是覆盖语义。

### 1.2 Node(节点): 普通函数

```python
def intake_node(state: AttributionState) -> dict:
    ...干话...
    return {"diff": snapshot}     # 只返回"我要更新的键", 框架合并进白板
```

节点就是**接收整个 State、返回部分更新**的普通 Python 函数。没有任何魔法——你在 demo 里看过的 `add_node("intake", intake_node)` 就是把这个函数注册到图上。

### 1.3 Checkpointer(检查点): 存档机制

```python
g.compile(checkpointer=checkpointer)
```

编译图时挂上 PostgresSaver, 之后**每执行完一个节点**, 框架自动把当前 State 序列化写进 PG(`checkpoints/checkpoint_blobs/checkpoint_writes` 三张表)。这就是你在 pgAdmin 红框里看到的那三张表。

**类比打地鼠机**: 游戏机(checkpoint)每过一关自动存档; 机器断电(进程重启), 开机(下次请求)读档, 从上一关继续。没人手写"读档/存档"代码——LangGraph 内置。

---

## 2. 图的结构(graph.py 组装段)

```python
def build_graph(checkpointer):
    g = StateGraph(AttributionState)             # 白板的"模板"
    g.add_node("intake", intake_node)            # 注册 5 个节点(纯函数)
    ...
    g.add_edge(START, "intake")                  # 固定边
    g.add_edge("intake", "investigate")
    g.add_edge("investigate", "propose")
    g.add_edge("propose", "approval")
    g.add_conditional_edges("approval", route_after_approval,   # 条件边: 按 approval.action 分流
                            {"execute": "execute", "investigate": "investigate"})
    g.add_edge("execute", END)
    return g.compile(checkpointer=checkpointer)  # 挂存档机制, 编译成可运行图
```

流程图:

```
START → intake → investigate → propose → approval ─┬─ APPROVE/AUTO → execute → END
                     ↑         (LLM)      (LLM)    │
                     └──── REJECT(带原因回流) ───────┘
                                  approval 节点内可能 interrupt() 挂起
```

记住角色分工: **intake/approval/execute 是确定性代码, LLM 只出现在 investigate/propose**。LLM 永远不碰账务。

---

## 3. 点击"归因"按钮: 完整代码流转(逐步)

### 第 0 步: 前端发请求

```javascript
POST /api/diffs/{id}/investigate   →  routes.py 的 investigate()
```

### 第 1 步: 路由层做四件事(routes.py)

```python
lock = _diff_lock(diff_id)                 # ① 进程级并发锁: 同一差错单禁止双击重复归因
...
with gmod.get_checkpointer() as cp:        # ② 打开 PostgresSaver 连接
    app = gmod.build_graph(cp)             # ③ 现场构建图(结构在代码里, 不存库)
    interrupted = gmod.is_interrupted(app, diff_id)   # ④ 查 checkpoint: 这单是否已挂起?
    if not interrupted:
        gmod.start_or_resume(app, diff_id, None)      # 新会话: 从 START 跑
    state = gmod.state_summary(app, diff_id)          # 读最终状态给前端
```

注意两点:
- **图每次请求现建**——结构是代码, 不需要"启动时注册一次";
- `start_or_resume` 是同一个入口——**新会话传初始输入, 挂起的会话传 resume**, 图自己知道从哪继续(读档)。

### 第 2 步: 图开始跑, 逐节点推演(以 Case 9 分润未入账 0.30 元为例)

#### 节点 1: intake(纯代码)

- 从差错池表读最新数据, 组装快照 `{diff_type: 6, amount: "0.30", ...}`
- 把 `thread_id = diff-185` 写回差错池表(差错单 ↔ 图会话 绑定关系落库)
- 返回 `{"diff": 快照}` → 白板上有了输入

#### 节点 2: investigate(LLM 循环查证) —— 项目里最"智能"的环节

本质是**受控的 ReAct 循环**:

```
准备: system 提示词(你是差错归因专家+工具清单+JSON 协议) + user(差错单快照+已有证据)

循环最多 5 轮(agent_max_steps):
  ① LLM 输出一个 JSON: {"tool": "query_channel_bills", "args": {...}} 或 {"done": true}
  ② 确定性代码 execute_tool() 真的去查库/调查单接口, 拿到 observation
  ③ 观察结果追加进 evidence: ["[query_channel_bills] 通道账单 chn=... 成功 300.00"]
  ④ 把观察结果喂回 LLM(messages.append), 继续下一轮
```

**为什么这样设计**: LLM 只负责"决定下一步查什么"(选工具、填参数), 所有查库动作由确定性代码执行, 结果喂回给它。杜绝了 LLM 编造数据——它说通道账单有 300 元, 必须是真的查出来的, 证据里带数据出处。这比 Function Calling 更原始但更可控, 也避免了框架耦合。

每轮产生的证据写入 `evidence`(追加式 State), **每轮结束 checkpoint 自动存档**。

#### 节点 3: propose(LLM 出报告 + 强校验)

- 把**全部证据链**喂给 LLM, 要求按 JSON Schema 输出报告:

```json
{
  "root_cause": "PROFIT_JOB_MISSED",      ← 8 个根因枚举之一
  "evidence": ["证据1(含出处)", "..."],
  "policy_ref": "agent-policy.md v2.0 §5",
  "suggestion": "SETTLE_PROFIT",           ← 白名单动作, LLM 不能发明新动作
  "confidence": 0.95,
  "risk_level": "LOW",
  "summary": "对账通过但分润任务漏跑..."
}
```

- `llm.chat_json(schema=AttributionReport)` 用 **Pydantic 强校验**: 枚举值对不对、confidence 是不是 0~1, 不合规格就重试(最多 3 次)
- 校验过的报告写入差错池 `ai_analysis_result`(留痕)

#### 节点 4: approval(确定性判定 + 可能挂起)

```python
auto = (
    report.risk_level in AUTO_RISK_LEVELS          # 风险=LOW
    and report.confidence >= 0.9                   # 置信度≥0.9
    and amount <= long_auto_amount                 # 小额
    and report.suggestion in AUTO_SUGGESTIONS      # 动作在白名单
)
if auto:   # 四条全满足 → 不打扰人, 直接走
    return {"approval": {"action": "AUTO", ...}}

# 有任何一条不满足 → 挂起:
raw = interrupt({"type": "APPROVAL_REQUIRED", "report": ..., ...})
# ↑ 这行执行时: 图【暂停】, approval 节点未完成,
#   当前 State 整个写进 PG checkpoint, invoke() 调用返回
```

`interrupt()` 是理解 LangGraph 的关键: 它像"**带存档的 return**"——执行到这, 图停, 状态落库, HTTP 响应先回去(前端显示"归因完成, 等待审批")。**此时没有 await 轮询、没有长连接, 整个图就是"冻结"在 PG 里的一个状态**。

#### (可能)节点 5: execute(纯代码, 永不挂起)

只有 AUTO 直通或人工点"通过"才会走到这。调 `run_execute()`(executor.py): 白名单动作落地账务——补分润按代理链计算入账、冲正逐级扣回+挂账、修正状态……全程幂等, 动作清单固化到差错单。

---

## 4. 中途的"暂停-恢复"机制(PostgresSaver 的价值)

### 场景 A: 点"归因"后挂起 → 隔天点"通过"

```
第 1 次请求(归因):
  intake→investigate→propose→approval[interrupt!] → State 存 PG → HTTP 返回
  (进程甚至可以重启, 无所谓——状态在库里)

第 2 次请求(审批, 可能隔了一天):
  POST /api/diffs/{id}/approve
  → resume = {"action": "APPROVE", "operator": "web_ops"}
  → graph.invoke(Command(resume=resume), config)   ← 关键: 带 resume 恢复
  → 图从 checkpoint 读档: 白板恢复到 approval 节点执行一半的样子
  → interrupt() 这行"返回"了, raw = resume 的内容(审批决策)
  → 路由: APPROVE → execute 节点 → END
```

**PostgresSaver 解决的问题**: 跨请求、跨进程、跨天的状态存活。内存方案(比如把图对象放全局变量)在多 worker 部署、进程重启时全部失效——这就是"为什么必须是 PostgreSQL"而不是内存字典。

### 场景 B: 驳回回流(图的"条件边"价值)

```
审批点了 REJECT(带原因) → interrupt 恢复后 raw=REJECT 决策
→ approval 节点把 reason 写进 State["rejection"]
→ 条件边 route_after_approval: action==REJECT → 回 investigate
→ investigate 的提示词追加: "上一轮被驳回, 原因: xxx, 请补充查证修正结论"
→ retry_count+1, 重新走 propose→approval(可能再挂起)
```

LLM 拿到驳回原因针对性重查, 而不是从零开始——回流是图的条件边天然支持的, 手搓状态机这里是复杂分支地狱。

### 如何"读档"而不"跑图"(时间线接口)

```python
state = graph.get_state(thread_config(diff_id))   # 只读不跑
# state.next    → 图接下来该跑哪个节点(挂起时 = ["approval"])
# state.values  → 白板当前内容(evidence/report/approval)
# state.tasks   → 是否有未决的 interrupt
```

`get_state` 是纯读档, 不触发任何节点执行——时间线接口就是用它把"归因进行到哪、证据是什么、是否等你审批"展示出来的。

---

## 5. checkpoint 三张表对照(你在 pgAdmin 看到的)

| 表 | 存什么 | 一句话 |
|---|---|---|
| `checkpoints` | 每个 thread 的状态快照索引: 哪个节点、第几版 | "存档目录" |
| `checkpoint_blobs` | State 每个字段的序列化二进制(blob) | "存档内容本体" |
| `checkpoint_writes` | 每次节点执行的增量写入(含 interrupt 待决数据) | "操作日志" |

验证过的事实: `thread_id = diff-1、diff-185...` 每差错单一会话; 每走一个节点 `versions+1`, 所以**任意历史版本可回溯**。

**再次强调: 图结构不在库里。** 五个节点和边是 `graph.py` 代码, 每次请求 `build_graph` 现建; 库里只有"运行时状态"。

---

## 6. 全链路时序图(对照着走一遍代码)

```
前端                     routes.py                    LangGraph                    PG
 │ POST /investigate      │                             │                          │
 │───────────────────────→│ 加锁                         │                          │
 │                        │ get_checkpointer()───────────│──────────────────────────→│ (checkpoint 连接)
 │                        │ build_graph(cp)              │                          │
 │                        │ start_or_resume(graph, id, None)                        │
 │                        │   graph.invoke(初始State)    │                          │
 │                        │                             │ intake: 读差错单写thread_id│──→ 差错池表
 │                        │                             │ [checkpoint 存档]         │──→ checkpoints
 │                        │                             │ investigate: LLM×N 轮     │
 │                        │                             │   每轮 execute_tool 查库  │──→ 流水/账单表
 │                        │                             │   evidence 追加           │
 │                        │                             │ [checkpoint 存档]         │──→ checkpoints
 │                        │                             │ propose: LLM 出报告       │
 │                        │                             │   Pydantic 校验           │
 │                        │                             │   报告写差错单留痕         │──→ 差错池表
 │                        │                             │ approval: 四条件判定      │
 │                        │                             │   不满足→ interrupt()     │
 │                        │                             │   [State 冻结入 checkpoint]│──→ checkpoints
 │←─── "等待审批" ─────────│←── invoke 返回 ─────────────│                          │
 │                        │                             │                          │
 │        (用户可能隔天)   │                             │                          │
 │ POST /approve          │                             │                          │
 │───────────────────────→│ resume={"action":"APPROVE"} │                          │
 │                        │ graph.invoke(Command(resume), config)                   │
 │                        │                             │ 读档: 恢复到 approval 半路 │←── checkpoints
 │                        │                             │ interrupt 返回=审批决策    │
 │                        │                             │ route: APPROVE→execute    │
 │                        │                             │ execute: run_execute()    │──→ 差错池表+账户表
 │                        │                             │ [checkpoint 存档]         │
 │←─── 时间线(闭环) ───────│                             │                          │
```

---

## 7. 常见困惑 FAQ

**Q1: 图为什么每次请求都 build? 图不能是全局单例吗?**
可以(性能更好), demo 项目选现建是为了生命周期清晰(checkpointer 连接随请求开关)。生产可模块级缓存图对象, checkpointer 连接池化。

**Q2: interrupt 之后, `graph.invoke` 是怎么"停"的?**
LangGraph 在 approval 节点抛出特殊内部信号, 框架捕获后: 把当前 State 存 checkpoint, `invoke()` 正常返回(返回值是挂起时的状态)。不是多线程挂起, 是"存档-返回"。

**Q3: 审批时怎么知道该从哪恢复?**
`thread_id=diff-{id}` 就是钥匙。checkpoint 表按 thread_id 索引, `graph.invoke(Command(resume=...), config)` 带着 thread_id 去读档, 框架知道恢复到 interrupt 的精确位置。

**Q4: 驳回回流会死循环吗?**
不会无限: propose 会 retry_count+1, 前端展示驳回次数; 生产可加"最多驳回 N 次→强制转人工"的闸(当前未加, 是已知待完善项)。

**Q5: LLM 挂了/超时怎么办?**
investigate/propose 的 LLM 调用失败会让节点抛异常 → invoke 失败 → 差错单仍是"待处理", 可重新点归因。已产出的证据在 checkpoint 里, 重跑时 intake 重载, investigate 从空证据开始(注: 部分恢复是已知简化)。

**Q6: 为什么证据链这么重要?**
时间线展示的每一行证据都带数据出处(`[query_channel_bills] 通道账单...`), 监管审计问"这个结论哪来的"时, 每一环都可回溯到具体表数据。这是"AI 可审计"的落地。

---

## 8. 学习路径建议(从 demo 到看懂本项目)

1. 先手写一个 3 节点小图(StateGraph + 两个普通函数节点 + 条件边), 不加 checkpointer——理解 State/节点/边
2. 加 `MemorySaver` 跑 interrupt/resume——理解"暂停-恢复"不依赖 PG
3. 换 `PostgresSaver`, 重启 Python 进程再 resume——**亲眼看状态跨进程存活**, 这是本项目架构的核心体验
4. 回来读 `graph.py`, 逐节点对照第 3/4 节

第 3 步体验过, 后面全是水到渠成。
