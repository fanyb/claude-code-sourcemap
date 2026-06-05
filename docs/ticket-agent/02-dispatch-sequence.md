# 工单 Agent —— 协调者派单链路（时序图）

> 源码出处：`coordinator/coordinatorMode.ts`、`tools/TeamCreateTool/prompt.ts`、
> `tools/SendMessageTool`、`tools/AgentTool`、`utils/tasks.ts`（`claimTask`）。
> 本文把 Claude Code 的「coordinator + teammates + 共享 task list」机制，翻译成
> 工单业务里的「调度员 agent 分诊 + 派单 + 专员 agent 处理 + 收结果」。

---

## 1. 角色映射

| Claude Code 概念 | 源码 | 工单业务对应 |
|------------------|------|--------------|
| **Coordinator（协调者）** | `getCoordinatorSystemPrompt` `coordinatorMode.ts:110` | **调度员 agent**：分诊、派单、汇总、和用户对话 |
| **Worker / Teammate（执行者）** | `AgentTool` + `TeamCreate` | **专员 agent**：实际处理单张工单 |
| **Team = TaskList** | `TeamCreateTool/prompt.ts:31` | 一个工单队列 = 一支客服小队 |
| **Task** | `utils/tasks.ts` | **工单** |
| `TaskUpdate(owner=…)` | `TaskUpdateTool` | **派单 / 认领** |
| `SendMessage` | `SendMessageTool` | 调度员 ↔ 专员通信 |
| `TaskStop` | `TaskStopTool` | 撤回/中止一张正在处理的工单 |
| `<task-notification>` | `coordinatorMode.ts:150` | 专员处理完后回灌给调度员的结构化结果 |

**关键约束（源码原文）**：
- 调度员的每条输出都是说给**用户**的；专员的结果只是内部信号，"never thank or acknowledge them"。
- 专员看不到调度员的对话历史 → **每个派单 prompt 必须自包含**（`coordinatorMode.ts` §5）。
- 并发是核心优势：只读/研究类任务尽量并行 fan-out；写类任务对同一批资源串行。

---

## 2. 派单两种模式（源码里都存在，工单可二选一或混用）

### 模式 A：「主动派单」—— 调度员把工单 owner 指给空闲专员
来自 `TeamCreate` 工作流（`TeamCreateTool/prompt.ts:41`）：
> "Assign tasks using TaskUpdate with `owner` to give tasks to idle teammates."

### 模式 B：「认领制」—— 专员自己从队列里挑未分派、未阻塞的工单
来自 task list 协调（`TeamCreateTool/prompt.ts` 末尾 + `claimTask` `utils/tasks.ts:541`）：
> "Claim unassigned, unblocked tasks with TaskUpdate (set owner to your name).
> **Prefer tasks in ID order** (lowest ID first)."

`claimTask` 在认领时做的原子校验（`utils/tasks.ts:574`）：
1. 已被别人认领 → `already_claimed`
2. 已完成 → `already_resolved`
3. 还有未完成的 `blockedBy` 前置单 → `blocked`
4. （可选）该专员已有未完成工单 → `agent_busy`（`checkAgentBusy`，防一人占多单）
全程持文件锁，避免两个专员同时认领同一张单的 TOCTOU 竞态。

---

## 3. 主时序图（模式 A：主动分诊 + 派单）

```mermaid
sequenceDiagram
    autonumber
    actor User as 客户/系统
    participant Disp as 调度员 Agent (Coordinator)
    participant Q as 工单队列 (TaskList, 磁盘/DB)
    participant W1 as 专员 Agent A (Worker)
    participant W2 as 专员 Agent B (Worker)

    User->>Disp: 新工单事件 / 一批工单
    Note over Disp: 分诊：判断优先级、是否拆单、依赖关系

    Disp->>Q: TicketCreate(#101 退款审查)
    Disp->>Q: TicketCreate(#102 给客户回邮件)
    Disp->>Q: TicketUpdate(#102, blockedBy=[#101])
    Note over Q: #102 被 #101 阻塞，未就绪

    rect rgb(235,245,255)
    Note over Disp,W2: 并行 fan-out（独立工单同时派）
    Disp->>W1: Agent(subagent_type=worker,<br/>prompt=自包含的 #101 处理说明)
    Disp->>Q: TicketUpdate(#101, owner=A, status=in_progress)
    end

    Note over Disp: 派单后立即结束本轮，告诉用户"已派 A 处理 #101"
    Disp-->>User: 已开始处理退款审查，稍后汇报

    W1->>Q: TicketGet(#101) 读取上下文
    W1->>W1: 执行（查账、核验、调用工具）
    W1->>Q: TicketUpdate(#101, status=completed)
    W1-->>Disp: <task-notification> #101 completed<br/>result=退款已核准, 金额¥240

    Note over Disp: 收到结果→必须自己"消化"(synthesize),<br/>不能直接"based on your findings"甩给下一个

    Note over Q: #101 完成→#102 自动解除阻塞
    Disp->>W2: Agent(worker, prompt=给客户回邮件<br/>含退款结论¥240 等全部上下文)
    Disp->>Q: TicketUpdate(#102, owner=B, status=in_progress)
    W2->>Q: TicketUpdate(#102, status=completed)
    W2-->>Disp: <task-notification> #102 completed

    Disp-->>User: 两张单都处理完了：退款已核准并已回复客户
```

---

## 4. 异常与中止链路（源码 §6 + TaskStop）

```mermaid
sequenceDiagram
    autonumber
    participant Disp as 调度员
    participant W as 专员 Agent
    participant Q as 工单队列

    Note over Disp,W: 情况一：专员处理失败
    W-->>Disp: <task-notification> status=failed<br/>summary="调用支付网关超时"
    Note over Disp: 不丢单：保持 in_progress（不准标 completed）
    Disp->>W: SendMessage(同一专员, 带完整错误上下文,<br/>"改用备用网关重试")
    Note over Disp: 复用专员已加载的上下文，比重开一个更省

    Note over Disp,W: 情况二：派错方向 / 客户改需求
    Disp->>W: TaskStop(task_id) 中止
    Q-->>Q: 该工单可被重新派发/认领
    Disp->>W: SendMessage(纠正后的指令)

    Note over Disp,W: 情况三：被阻塞
    W->>Q: claimTask(#205) → reason=blocked (blockedBy 未完成)
    W-->>Disp: 无可处理工单，前置单未完成
    Note over Disp: 调度员去推进/重派那张阻塞单
```

**完成判定铁律**（来自 `TodoWriteTool/prompt.ts`，工单场景照抄）：
> 出现错误、处理不完整、前置未解决、找不到必要信息时——**绝不允许把工单标 `completed`**；
> 被阻塞就保持 `in_progress` 并新建一张"描述阻塞原因"的工单。这是防"假性关单"的核心。

---

## 5. 结果回灌格式（`<task-notification>`，`coordinatorMode.ts:150`）

专员处理完，结果不是普通聊天，而是一段**结构化 XML**，以 user-role 消息回到调度员：

```xml
<task-notification>
  <task-id>{专员 agentId}</task-id>
  <status>completed|failed|killed</status>
  <summary>人类可读的结果摘要</summary>
  <result>专员的最终文字结论</result>
  <usage><total_tokens>N</total_tokens><tool_uses>N</tool_uses><duration_ms>N</duration_ms></usage>
</task-notification>
```

工单业务可以原样借用：调度员靠 `<task-id>` 用 `SendMessage(to=task-id, …)` 继续追问同一个专员；
靠 `<status>` 决定是汇报用户还是重试；`<usage>` 用于成本/工时统计。

---

## 6. 事件驱动 vs 轮询（工单 SLA 关键）

源码远程会话用 **webhook 唤醒**（`subscribe_pr_activity`，事件以 user 消息形式到达），
而不是 `sleep` 轮询。工单业务务必照此做：

- **新工单 / 客户新回复到达** → 事件唤醒调度员，而非循环 poll。
- **SLA 超时提醒** → 用 `ScheduleCronTool` 那种定时任务，到点唤醒，而非常驻轮询。
- 源码反复强调："Never use Bash `sleep` to wait for external events." 工单 agent 同理。

---

## 7. 落地选型建议

| 你的规模 | 建议 |
|----------|------|
| 单 agent、低并发 | 只用 §1 数据模型 + 5 个 CRUD 工具，调度员=专员合一，跳过 fan-out |
| 多专员、需并行 | 上模式 A/B 派单 + `<task-notification>` 回灌 + 文件锁/行锁防并发 |
| 强 SLA / 合规 | 叠加 §3(权限层) + 事件驱动唤醒 + cron SLA 巡检 |

下一篇：`skeleton/` —— 把以上落成可运行的最小代码骨架。
