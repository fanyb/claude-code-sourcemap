# 工单 Agent —— 数据模型 + 工具协议设计

> 本文从 Claude Code 2.1.88 还原源码（`restored-src/src/utils/tasks.ts`、`tools/Task*`）中抽取
> "任务/工单系统"的可复用设计，并改写为面向**工单业务（ticket / work-order）** 的规范。
> 对照源码位置已在每节标注，便于回查。

---

## 0. 核心设计哲学（先记住这三条）

源码里 Task 系统贯穿始终的三个原则，做工单 agent 请照抄：

1. **工单是持久化实体，不是 LLM 的记忆。**
   每个工单是磁盘上一个 `{id}.json` 文件（`utils/tasks.ts:284 createTask`）。LLM 只通过一组
   CRUD 工具去读写它。Agent 重启、换 session、多 agent 并发，工单状态都不丢。

2. **工单之间是一张依赖图（DAG），不是一条线性列表。**
   每个工单带 `blocks` / `blockedBy` 两个数组（`TaskSchema`，`utils/tasks.ts:76`）。
   "认领/开工"时会检查是否有未完成的前置工单挡着（`claimTask`，`utils/tasks.ts:583`）。

3. **owner 决定谁在处理，状态机决定能不能关单。**
   `owner`（处理人 agent）+ `status`（三态机）+ 严格的"完成判定"共同保证不会假性关单。

---

## 1. 工单数据模型

### 1.1 原始 `Task` schema（`utils/tasks.ts:76`）

```ts
export const TaskSchema = z.object({
  id:          z.string(),                              // 自增 ID（字符串）
  subject:     z.string(),                              // 标题，祈使句
  description: z.string(),                              // 要做什么
  activeForm:  z.string().optional(),                   // 进行时文案，用于 UI spinner
  owner:       z.string().optional(),                   // 处理人（agent ID / teammate 名）
  status:      z.enum(['pending','in_progress','completed']),
  blocks:      z.array(z.string()),                     // 本工单"挡住"的工单 ID
  blockedBy:   z.array(z.string()),                     // "挡住"本工单的工单 ID
  metadata:    z.record(z.string(), z.unknown()).optional(), // 任意扩展字段
})
```

### 1.2 改写成工单业务模型

工单业务比"待办"多了优先级、SLA、渠道、客户等维度。把这些塞进 `metadata` 不够清晰，
建议提级为一等字段。下面是建议的 `Ticket` schema：

```ts
const TicketSchema = z.object({
  // —— 与源码 Task 一一对应的核心字段 ——
  id:          z.string(),
  subject:     z.string(),                    // 工单标题
  description: z.string(),                     // 详情（要包含足够上下文让"别的 agent"也能接手）
  activeForm:  z.string().optional(),          // "正在退款…" 这类进行时文案
  owner:       z.string().optional(),          // 处理人；undefined = 待分派
  status:      z.enum(['pending','in_progress','completed']),
  blocks:      z.array(z.string()),
  blockedBy:   z.array(z.string()),

  // —— 工单业务扩展字段（源码里走 metadata，这里提级）——
  priority:    z.enum(['low','normal','high','urgent']).default('normal'),
  channel:     z.string().optional(),          // 来源渠道：email / web / slack …
  requester:   z.string().optional(),          // 提单客户
  tags:        z.array(z.string()).default([]),
  slaDueAt:    z.string().datetime().optional(),// SLA 截止时间
  createdAt:   z.string().datetime(),
  updatedAt:   z.string().datetime(),
  metadata:    z.record(z.string(), z.unknown()).optional(),
})
```

> **状态机说明（重要）**：源码刻意只保留三态 `pending → in_progress → completed`
> （`TASK_STATUSES`，`utils/tasks.ts:69`）。源码注释里能看到，早期版本有 `open/resolved/planning/
> implementing/reviewing/verifying` 等更细的状态，**后来被合并掉了**（`getTask` 里的 migration，
> `utils/tasks.ts:319`）。教训：**状态越少，LLM 越不容易乱跳状态。** 工单业务如果确实需要
> "等待客户回复 / 已升级"这类状态，优先用 `metadata.subStatus` 表达，主状态机保持三态。

### 1.3 持久化与并发（`utils/tasks.ts`）

工单 agent 大概率会有多个 agent / 多个 session 并发改同一批工单，源码的做法值得抄：

| 机制 | 源码位置 | 作用 |
|------|----------|------|
| 每个工单一个 `{id}.json` | `getTaskPath` `utils/tasks.ts:230` | 单工单读写互不干扰 |
| 文件锁 `proper-lockfile` | `LOCK_OPTIONS` `utils/tasks.ts:104` | 防并发写坏；retry 30 次、5–100ms 退避，按 10+ 并发 agent 估算 |
| 自增 ID + 高水位标记 | `findHighestTaskId` `:271`、`.highwatermark` | 删单后 ID 也不复用，避免悬挂引用 |
| 删单级联清引用 | `deleteTask` `:393` | 删一个工单时，从所有 `blocks/blockedBy` 里摘掉它 |
| 路径名消毒 | `sanitizePathComponent` `:216` | 防 `owner`/`id` 里的 `../` 路径穿越 |
| 变更广播信号 | `notifyTasksUpdated` `:60` | 同进程内 UI/其他 agent 即时刷新 |

> 你若用数据库（Postgres）代替文件，这些就分别对应：行级锁/事务、序列、外键级联、
> 输入校验、`LISTEN/NOTIFY`。**抽象不变，实现可换。**

---

## 2. 工具协议（给 LLM 用的 CRUD 工具集）

源码把工单操作拆成 5 个独立工具，每个职责单一。这是关键设计——**不要做一个万能
`manage_ticket` 工具**，拆开后 LLM 调用更准、权限更好控、并发标记更精确。

| 工具 | 源码 | 职责 | 只读 | 并发安全 |
|------|------|------|:---:|:---:|
| `TicketCreate` | `TaskCreateTool` | 建单，默认 `pending` 无 owner | ✗ | ✓ |
| `TicketUpdate` | `TaskUpdateTool` | 改 status/owner/blocks/字段 | ✗ | ✗ |
| `TicketList`   | `TaskListTool`   | 列出工单（可按 owner/status 过滤） | ✓ | ✓ |
| `TicketGet`    | `TaskGetTool`    | 取单个工单详情 | ✓ | ✓ |
| `TicketStop`   | `TaskStopTool`   | 停掉正在处理某工单的执行者 | ✗ | ✗ |

### 2.1 每个工具该声明的元数据（来自 `Tool.ts` 接口）

源码的 `Tool` 接口（`Tool.ts:386` 起）里，对可靠性最关键的几个字段，工单工具都要有：

```ts
{
  name: 'TicketCreate',
  inputSchema,                              // zod schema，执行前强校验
  isReadOnly:        (input) => false,      // 写工具 → false
  isConcurrencySafe: (input) => true,       // 建单互不冲突 → true，可并行
  async description() { return DESCRIPTION },// 一句话工具说明
  async prompt()      { return getPrompt()  },// 详细用法（含 when-to-use / 字段说明）
  validateInput,                            // 业务级校验（可选）
  async call(input, context) { /* … */ },   // 真正执行
  mapToolResultToToolResultBlockParam,      // 结果如何回灌给模型
}
```

源码 `TaskCreateTool.ts:51` 还有两个细节值得抄：
- `isConcurrencySafe() => true`：建单之间无依赖，框架可并行执行多个建单调用。
- `maxResultSizeChars: 100_000`：限制单次工具结果回灌大小，防 context 爆。

### 2.2 `TicketCreate` 的执行逻辑（`TaskCreateTool.ts:75 call`）

源码建单流程，逐步对应到工单：

```
1. createTask(listId, { subject, description, status:'pending', owner:undefined,
                         blocks:[], blockedBy:[], metadata })   // 拿到自增 id
2. 跑 "ticket-created" 钩子（executeTaskCreatedHooks）           // ★ 见 §3
   - 若钩子返回 blockingError → 删掉刚建的单并抛错（建单被拒）
3. 返回 { task: { id, subject } }
4. 工具结果文案： "Ticket #{id} created successfully: {subject}"
```

> 注意第 2 步：**建单不是无条件成功的。** 钩子可以否决建单（比如重复工单、缺必填字段、
> 超出配额）。这给了你一个干净的"准入校验"挂载点。

### 2.3 `TicketUpdate` 的字段与"开工自动认领"（`TaskUpdateTool.ts`）

输入 schema（`TaskUpdateTool.ts:37`）允许部分更新：

```ts
z.strictObject({
  taskId:      z.string(),
  subject:     z.string().optional(),
  description: z.string().optional(),
  status:      TaskStatusSchema.or(z.literal('deleted')).optional(), // 'deleted' 当成软删动作
  blocks:      z.array(z.string()).optional(),
  blockedBy:   z.array(z.string()).optional(),
  owner:       z.string().optional(),
  metadata:    z.record(z.string(), z.unknown()).optional(),
})
```

一个非常聪明的细节（`TaskUpdateTool.ts:185` 注释）：
> **当一个执行者把工单置为 `in_progress` 却没显式给 owner 时，自动把 owner 设成它自己。**
> 这样 UI 才能把"进行中的工单"对应到具体处理人。

工单业务直接受益：客服 agent 一旦"开始处理"，系统自动认领，避免出现"在处理但无人负责"的悬空单。

---

## 3. 建单/改单钩子（准入控制 + 审批）

源码每次建单都会跑 `executeTaskCreatedHooks`（`TaskCreateTool.ts:84`）。钩子可返回
`blockingError` 来**否决**这次操作。这正是工单业务里"准入/合规/审批"的挂载点：

工单场景能用钩子做的事：
- **去重**：建单前查是否已有同 requester+subject 的开放工单 → 有则否决，提示去更新已有单。
- **必填校验**：urgent 工单必须有 `slaDueAt`，否则否决。
- **配额/限流**：同一渠道每分钟建单数上限。
- **审批**：高风险操作（关单退款）走 §4 的权限层而非建单钩子。

---

## 4. 权限模型（高风险工单操作要人工审批）

源码权限模型（`types/permissions.ts`）四种 behavior：`allow / ask / deny / passthrough`，
配合 `PermissionMode`（含 plan 模式）。映射到工单业务：

| behavior | 工单场景 |
|----------|----------|
| `allow`  | 查询、加备注、改标签等低风险操作，直接放行 |
| `ask`    | 关单、退款、改优先级到 urgent、升级 → **弹出人工确认** |
| `deny`   | 越权操作（A 客服改 B 客服私有工单）直接拒绝 |
| `passthrough` | 交给上层规则继续判断 |

`EnterPlanModeTool` / plan 模式的玩法尤其适合**高风险工单**：agent 先产出"我打算这样处理这张退款单"
的方案，经人工批准后才真正执行写操作。

---

## 5. 一句话总览

> **把工单建成磁盘/库里的持久实体（带三态机 + 依赖图 + owner），用 5 个单一职责的 CRUD 工具
> 暴露给 LLM；建单走准入钩子，关单/退款走 `ask` 权限；开工时自动认领。** 这套结构直接照搬源码即可。

下一篇：`02-dispatch-sequence.md` —— 协调者如何分诊、派单、收结果（含时序图）。
骨架代码：`skeleton/` —— 可运行的最小工单 agent。
