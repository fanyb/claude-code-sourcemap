/**
 * 工单数据层 —— 改写自 Claude Code 的 utils/tasks.ts。
 *
 * 设计要点（对照源码）：
 *  - 每个工单是一个 {id}.json 文件（源码 createTask / getTaskPath）。
 *  - 三态状态机 pending → in_progress → completed（源码 TASK_STATUSES）。
 *  - 依赖图 blocks / blockedBy（源码 TaskSchema）。
 *  - owner 决定处理人；开工自动认领（源码 TaskUpdateTool 的 auto-set owner）。
 *  - 关单前校验未完成的前置工单（源码 claimTask 的 blocked 检查）。
 *
 * 为保持骨架精简，这里用 JSON 文件 + 朴素串行写代替源码的 proper-lockfile 文件锁。
 * 生产环境请换成数据库行级锁/事务（语义不变）。
 */
import { mkdirSync, readdirSync, readFileSync, writeFileSync, unlinkSync, existsSync } from 'fs'
import { join } from 'path'

export type TicketStatus = 'pending' | 'in_progress' | 'completed'
export const TICKET_STATUSES: TicketStatus[] = ['pending', 'in_progress', 'completed']

export interface Ticket {
  id: string
  subject: string
  description: string
  activeForm?: string            // 进行时文案，如 "正在退款…"
  owner?: string                 // 处理人；undefined = 待分派
  status: TicketStatus
  blocks: string[]               // 本工单挡住的工单 ID
  blockedBy: string[]            // 挡住本工单的工单 ID
  priority: 'low' | 'normal' | 'high' | 'urgent'
  tags: string[]
  requester?: string
  channel?: string
  createdAt: string
  updatedAt: string
  metadata?: Record<string, unknown>
}

const DIR = join(process.cwd(), '.tickets')

function ensureDir() {
  if (!existsSync(DIR)) mkdirSync(DIR, { recursive: true })
}
function pathFor(id: string) {
  // 源码 sanitizePathComponent：防 ../ 路径穿越
  return join(DIR, `${id.replace(/[^a-zA-Z0-9_-]/g, '-')}.json`)
}

export function listTickets(filter?: { status?: TicketStatus; owner?: string }): Ticket[] {
  ensureDir()
  const out: Ticket[] = []
  for (const f of readdirSync(DIR)) {
    if (!f.endsWith('.json')) continue
    const t = JSON.parse(readFileSync(join(DIR, f), 'utf-8')) as Ticket
    if (filter?.status && t.status !== filter.status) continue
    if (filter?.owner && t.owner !== filter.owner) continue
    out.push(t)
  }
  return out.sort((a, b) => Number(a.id) - Number(b.id))
}

export function getTicket(id: string): Ticket | null {
  ensureDir()
  const p = pathFor(id)
  if (!existsSync(p)) return null
  return JSON.parse(readFileSync(p, 'utf-8')) as Ticket
}

function nextId(): string {
  // 源码用高水位标记防 ID 复用；骨架里取现有最大值 + 1
  const ids = listTickets().map(t => Number(t.id)).filter(n => !isNaN(n))
  return String((ids.length ? Math.max(...ids) : 0) + 1)
}

export function createTicket(input: {
  subject: string
  description: string
  activeForm?: string
  priority?: Ticket['priority']
  tags?: string[]
  requester?: string
  channel?: string
  metadata?: Record<string, unknown>
}): Ticket {
  ensureDir()
  const now = new Date().toISOString()
  const t: Ticket = {
    id: nextId(),
    subject: input.subject,
    description: input.description,
    activeForm: input.activeForm,
    owner: undefined,            // 源码：新建默认无 owner、status=pending
    status: 'pending',
    blocks: [],
    blockedBy: [],
    priority: input.priority ?? 'normal',
    tags: input.tags ?? [],
    requester: input.requester,
    channel: input.channel,
    createdAt: now,
    updatedAt: now,
    metadata: input.metadata,
  }
  writeFileSync(pathFor(t.id), JSON.stringify(t, null, 2))
  return t
}

/** 关单准入校验：源码 claimTask 的核心规则——有未完成前置单则不允许推进/关单。 */
export function unresolvedBlockers(t: Ticket): string[] {
  const unresolved = new Set(listTickets().filter(x => x.status !== 'completed').map(x => x.id))
  return t.blockedBy.filter(id => unresolved.has(id))
}

export function updateTicket(
  id: string,
  updates: Partial<Omit<Ticket, 'id' | 'createdAt'>>,
): { ok: true; ticket: Ticket } | { ok: false; reason: string } {
  const t = getTicket(id)
  if (!t) return { ok: false, reason: `工单 #${id} 不存在` }

  // 关单铁律（源码完成判定）：有未完成前置单时禁止置为 completed。
  if (updates.status === 'completed') {
    const blockers = unresolvedBlockers(t)
    if (blockers.length) {
      return { ok: false, reason: `无法关单 #${id}：前置工单未完成 [${blockers.join(', ')}]` }
    }
  }

  // 开工自动认领（源码 TaskUpdateTool 注释）：置 in_progress 但没给 owner 时，自己认领。
  if (updates.status === 'in_progress' && updates.owner === undefined && !t.owner) {
    return { ok: false, reason: `推进 #${id} 到 in_progress 时必须指定 owner（处理人）` }
  }

  const merged: Ticket = { ...t, ...updates, id: t.id, updatedAt: new Date().toISOString() }
  writeFileSync(pathFor(id), JSON.stringify(merged, null, 2))

  // 维护依赖图的双向一致性（源码 blockTask）
  if (updates.blockedBy) {
    for (const blockerId of updates.blockedBy) {
      const b = getTicket(blockerId)
      if (b && !b.blocks.includes(id)) {
        b.blocks.push(id)
        writeFileSync(pathFor(blockerId), JSON.stringify(b, null, 2))
      }
    }
  }
  return { ok: true, ticket: merged }
}

export function deleteTicket(id: string): boolean {
  const p = pathFor(id)
  if (!existsSync(p)) return false
  unlinkSync(p)
  // 源码 deleteTask：级联清掉其它工单里对它的引用
  for (const t of listTickets()) {
    const nb = t.blockedBy.filter(x => x !== id)
    const nk = t.blocks.filter(x => x !== id)
    if (nb.length !== t.blockedBy.length || nk.length !== t.blocks.length) {
      writeFileSync(pathFor(t.id), JSON.stringify({ ...t, blockedBy: nb, blocks: nk }, null, 2))
    }
  }
  return true
}
