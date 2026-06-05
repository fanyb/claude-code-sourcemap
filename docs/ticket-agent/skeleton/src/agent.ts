/**
 * 最小工单调度员 Agent —— 手写 agentic loop。
 *
 * 对应源码的 coordinator：调度员负责分诊、建单、派单、推进、关单，并和用户对话。
 * 这是单 agent（调度员=专员合一）的最小形态；要扩成"调度员派给多个专员 agent"，
 * 把 TicketUpdate(owner=...) 之后的执行换成 spawn 一个子 agent 即可（见 02-dispatch-sequence.md）。
 *
 * 用的是 Anthropic Messages API 的手动工具循环：
 *   create → 若 stop_reason==='tool_use' 则执行工具、回灌 tool_result → 再 create，直到 end_turn。
 * 模型：claude-opus-4-8（最新最强）。adaptive thinking 让它自行决定思考深度。
 */
import Anthropic from '@anthropic-ai/sdk'
import { toolDefinitions, runTool } from './tools.js'

const client = new Anthropic() // 读取环境变量 ANTHROPIC_API_KEY

const SYSTEM = `你是一个工单系统的调度员（coordinator）。你的职责：
- 分诊用户诉求：判断优先级，决定是否拆成多张工单，理清依赖关系。
- 用工具把工单落到持久化队列里，而不是自己记在脑子里。
- 推进、派单、关单，并向用户汇报。

工作规范：
- 建单前先 TicketList 查重，避免重复开单。
- 多张相关工单用 blockedBy 表达依赖（如"先审退款#101，再回邮件#102"）。
- 推进到 in_progress 前先用 TicketUpdate 设 owner（认领）。
- 关单铁律：出现错误、处理不完整、或前置工单未完成时，绝不要把工单标为 completed。
- 琐碎的一步小事直接答复用户，不必开单。`

export async function handle(userMessage: string): Promise<string> {
  const messages: Anthropic.MessageParam[] = [{ role: 'user', content: userMessage }]
  let finalText = ''

  // 手动 agentic loop —— 直到模型不再调用工具（end_turn）
  while (true) {
    const res = await client.messages.create({
      model: 'claude-opus-4-8',
      max_tokens: 16000,
      // adaptive thinking 是 Opus 4.8 的推荐设置；若本地 SDK 类型偏旧，运行时仍接受。
      thinking: { type: 'adaptive' } as unknown as Anthropic.ThinkingConfigParam,
      system: SYSTEM,
      tools: toolDefinitions(),
      messages,
    })

    // 收集本轮文本输出
    for (const block of res.content) {
      if (block.type === 'text') finalText += block.text
    }

    if (res.stop_reason !== 'tool_use') break

    // 把助手这一轮（含 tool_use 块）原样追加，再逐个执行工具、回灌 tool_result
    messages.push({ role: 'assistant', content: res.content })
    const toolResults: Anthropic.ToolResultBlockParam[] = []
    for (const block of res.content) {
      if (block.type === 'tool_use') {
        const { content, isError } = runTool(block.name, block.input)
        console.log(`  ↳ ${block.name}(${JSON.stringify(block.input)})\n    => ${content.split('\n')[0]}`)
        toolResults.push({
          type: 'tool_result',
          tool_use_id: block.id,     // 必须与 tool_use 的 id 对应
          content,
          is_error: isError,
        })
      }
    }
    messages.push({ role: 'user', content: toolResults })
  }

  return finalText
}

// —— demo：直接 node 运行时跑一段示例诉求 ——
if (process.argv[1] && process.argv[1].endsWith('agent.js')) {
  const ask = process.argv.slice(2).join(' ') ||
    '客户 lana 通过邮件投诉：上周的订单 #A240 多扣了 240 元，要求退款并给个书面答复。'
  handle(ask).then(t => console.log('\n=== 调度员回复 ===\n' + t))
}
