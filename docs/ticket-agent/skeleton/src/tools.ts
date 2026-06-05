/**
 * 工单工具集 —— 5 个单一职责工具，对应源码 tools/Task* 的设计。
 *
 * 每个工具 = { 定义(给 LLM 的 schema) + 执行器(真正干活) }。
 * 对照源码 Tool.ts 接口：name / description / inputSchema(input_schema) /
 *   isReadOnly / isConcurrencySafe / call。
 * 这里把元数据保留为注释，真正喂给 Anthropic API 的是 `definition`。
 */
import Anthropic from '@anthropic-ai/sdk'
import {
  createTicket, listTickets, getTicket, updateTicket, unresolvedBlockers,
  type TicketStatus, TICKET_STATUSES,
} from './ticketStore.js'

type Tool = {
  definition: Anthropic.Tool
  readOnly: boolean            // 源码 isReadOnly：只读工具可并行
  run: (input: any) => string  // 返回回灌给模型的文本（源码 renderResultForAssistant）
}

export const TICKET_TOOLS: Record<string, Tool> = {
  TicketCreate: {
    readOnly: false,
    definition: {
      name: 'TicketCreate',
      description:
        '创建一张新工单。仅在确有需要处理的事项时调用——琐碎的一步操作直接做，不要开单。' +
        '描述要写得足够详细，让另一个 agent 也能据此接手处理。',
      input_schema: {
        type: 'object',
        properties: {
          subject: { type: 'string', description: '工单标题，祈使句，如 "审查客户退款请求"' },
          description: { type: 'string', description: '要做什么，含足够上下文' },
          activeForm: { type: 'string', description: '进行时文案，如 "正在审查退款"' },
          priority: { type: 'string', enum: ['low', 'normal', 'high', 'urgent'] },
          tags: { type: 'array', items: { type: 'string' } },
          requester: { type: 'string', description: '提单客户' },
          channel: { type: 'string', description: '来源渠道：email/web/slack…' },
        },
        required: ['subject', 'description'],
      },
    },
    run: (i) => {
      const t = createTicket(i)
      return `工单 #${t.id} 已创建：${t.subject}（status=pending, 待分派）`
    },
  },

  TicketList: {
    readOnly: true,            // 查询类——并行安全
    definition: {
      name: 'TicketList',
      description: '列出工单。建单前先用它查重，避免重复开单。可按 status / owner 过滤。',
      input_schema: {
        type: 'object',
        properties: {
          status: { type: 'string', enum: TICKET_STATUSES },
          owner: { type: 'string' },
        },
      },
    },
    run: (i) => {
      const ts = listTickets(i)
      if (!ts.length) return '（无匹配工单）'
      return ts
        .map(t => `#${t.id} [${t.status}] (${t.priority}) ${t.subject}` +
          (t.owner ? ` — owner=${t.owner}` : ' — 未分派') +
          (t.blockedBy.length ? ` — blockedBy=[${t.blockedBy.join(',')}]` : ''))
        .join('\n')
    },
  },

  TicketGet: {
    readOnly: true,
    definition: {
      name: 'TicketGet',
      description: '读取单张工单的完整详情（含依赖、owner、metadata）。',
      input_schema: {
        type: 'object',
        properties: { ticketId: { type: 'string' } },
        required: ['ticketId'],
      },
    },
    run: (i) => {
      const t = getTicket(i.ticketId)
      if (!t) return `工单 #${i.ticketId} 不存在`
      const blockers = unresolvedBlockers(t)
      return JSON.stringify({ ...t, _unresolvedBlockers: blockers }, null, 2)
    },
  },

  TicketUpdate: {
    readOnly: false,
    definition: {
      name: 'TicketUpdate',
      description:
        '更新工单：改 status / owner / 依赖 / 字段。' +
        '推进到 in_progress 前请先设 owner（认领）。' +
        '关单铁律：出现错误、处理不完整、或前置工单未完成时，绝不要置为 completed——' +
        '保持 in_progress，并视情况新建一张描述阻塞原因的工单。',
      input_schema: {
        type: 'object',
        properties: {
          ticketId: { type: 'string' },
          subject: { type: 'string' },
          description: { type: 'string' },
          status: { type: 'string', enum: TICKET_STATUSES },
          owner: { type: 'string', description: '处理人（派单/认领）' },
          priority: { type: 'string', enum: ['low', 'normal', 'high', 'urgent'] },
          blockedBy: { type: 'array', items: { type: 'string' }, description: '前置工单 ID 列表' },
          tags: { type: 'array', items: { type: 'string' } },
        },
        required: ['ticketId'],
      },
    },
    run: (i) => {
      const { ticketId, ...updates } = i
      const r = updateTicket(ticketId, updates as Partial<{ status: TicketStatus }>)
      return r.ok
        ? `工单 #${ticketId} 已更新（${Object.keys(updates).join(', ')}）`
        : `更新被拒：${r.reason}`   // 准入校验失败回灌给模型，让它换策略
    },
  },

  TicketStop: {
    readOnly: false,
    definition: {
      name: 'TicketStop',
      description: '中止一张正在处理的工单：清空 owner 并退回 pending，使其可被重新派发/认领。',
      input_schema: {
        type: 'object',
        properties: {
          ticketId: { type: 'string' },
          reason: { type: 'string', description: '中止原因' },
        },
        required: ['ticketId'],
      },
    },
    run: (i) => {
      const r = updateTicket(i.ticketId, { owner: undefined, status: 'pending' })
      return r.ok
        ? `工单 #${i.ticketId} 已中止并退回队列${i.reason ? `（原因：${i.reason}）` : ''}`
        : `中止失败：${r.reason}`
    },
  },
}

/** 供 messages.create 的 tools 字段使用 */
export const toolDefinitions = (): Anthropic.Tool[] =>
  Object.values(TICKET_TOOLS).map(t => t.definition)

/** 分发执行；返回 tool_result 文本。源码会区分 is_error，这里简化为文本带错误说明。 */
export function runTool(name: string, input: unknown): { content: string; isError: boolean } {
  const tool = TICKET_TOOLS[name]
  if (!tool) return { content: `未知工具：${name}`, isError: true }
  try {
    return { content: tool.run(input), isError: false }
  } catch (e) {
    return { content: `工具执行异常：${(e as Error).message}`, isError: true }
  }
}
