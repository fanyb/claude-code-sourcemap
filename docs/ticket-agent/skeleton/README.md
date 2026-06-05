# 工单 Agent 最小骨架

一个可运行的最小"工单调度员 agent"，把 `../01-data-model-and-tool-protocol.md` 和
`../02-dispatch-sequence.md` 里从 Claude Code 源码提炼的设计落成代码。

## 它做了什么

```
用户诉求 ──▶ 调度员 Agent（Claude）──▶ 5 个工单工具 ──▶ 持久化工单队列(.tickets/*.json)
              │
              └─ 手动 agentic loop：模型调用工具 → 回灌 tool_result → 直到 end_turn
```

- **数据层** `src/ticketStore.ts`：三态机 + 依赖图(blockedBy/blocks) + owner，工单存成 `.tickets/{id}.json`。
  内置关单准入校验（前置未完成不许关单）和开工自动认领——都来自源码 `utils/tasks.ts`。
- **工具层** `src/tools.ts`：`TicketCreate / TicketList / TicketGet / TicketUpdate / TicketStop`
  五个单一职责工具，对应源码 `tools/Task*`。
- **Agent 层** `src/agent.ts`：手动工具循环，模型 `claude-opus-4-8` + adaptive thinking。

## 运行

```bash
cd docs/ticket-agent/skeleton
npm install
export ANTHROPIC_API_KEY=sk-ant-...
npm run demo        # 跑内置示例：一个退款投诉工单

# 或自定义诉求：
npm run build && node dist/agent.js "客户要求把工单 #3 升级为 urgent 并指派给 alice"
```

跑完后看 `.tickets/` 目录，能看到 agent 建出来的工单 JSON。

## 从这里往哪扩（对照两篇设计文档）

| 想要的能力 | 怎么加 |
|------------|--------|
| **多专员并行处理** | `TicketUpdate(owner=...)` 后，spawn 一个子 agent 跑该工单；结果用 `<task-notification>` 风格回灌调度员（见 02 文档 §3）|
| **高风险操作人工审批** | 给 `TicketUpdate` 关单/退款加一层 `ask` 权限（见 01 文档 §4），执行前 `AskUserQuestion` |
| **事件驱动** | 把"新工单/新回复到达"接成 webhook 唤醒 `handle()`，而非轮询（见 02 文档 §6）|
| **SLA 超时提醒** | 用定时任务（cron）扫 `listTickets({status})`，对超 `slaDueAt` 的单触发提醒 |
| **持久化换数据库** | `ticketStore.ts` 的文件读写换成 Postgres，文件锁换成行级锁/事务，语义不变 |

> 这是**单 agent**（调度员=专员合一）的最小形态，足以验证"工单作为持久实体 + LLM 通过工具操作它"
> 这套核心思路。规模化时再按上表演进。
