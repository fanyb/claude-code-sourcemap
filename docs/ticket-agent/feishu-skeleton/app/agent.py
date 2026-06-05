"""
工单客服 Agent —— 分析问题 + 检索知识库 + 分级回复。

核心是一个手动 agentic loop（Anthropic Messages API）：
  create → 若 stop_reason=='tool_use' 执行工具、回灌 tool_result → 直到 end_turn。
模型 claude-opus-4-8 + adaptive thinking（自行决定思考深度）。

「分级回复」靠两个工具 + system 里的明确判据实现（对应源码里 when-to-use 的写法）：
  - reply_answer  : 简单、有据可查 → 直接自动回复
  - escalate      : 复杂/高风险/查不到 → 转人工，附草稿

工具的「执行」与「定义」分离：responder 负责把回复真正落地到飞书，
所以同一套 agent 既能接飞书(FeishuResponder)，也能命令行测试(PrintResponder)。
"""
import time

import anthropic

from . import kb as kbmod
from . import tickets as ticket_store

client = anthropic.Anthropic()  # 读取环境变量 ANTHROPIC_API_KEY

SYSTEM = """你是飞书话题群里的工单客服 agent。每个话题(thread)就是一张工单。
你的职责：分析用户的问题，优先用知识库检索到的内容来回答。

工作流程：
1. 先调用 search_kb 检索相关知识（回答前必须检索，不要凭记忆答）。
2. 根据检索结果按下面的分级规则，调用 reply_answer 或 escalate。

分级规则（重要）：
- 满足「问题清晰 + 知识库有可靠依据」→ 调 reply_answer 直接回答，confidence 给 high 或 medium。
- 出现以下任一情况 → 调 escalate 转人工（并尽量给出 draft_answer 供人工参考）：
  · 知识库检索不到相关内容，或内容不足以回答
  · 涉及账号/订单/退款/投诉/赔付等需要核实身份或有金钱风险的事项
  · 问题含糊、需要更多信息，或明显超出知识库范围
  · 用户明确要求人工

回答要求：简洁、可执行；结尾用 sources 标注依据来源（如 faq.md#退款政策）。
绝不编造知识库里没有的信息。"""

TOOLS: list[anthropic.types.ToolParam] = [
    {
        "name": "search_kb",
        "description": "在 markdown 知识库里检索与问题相关的内容。回答前必须先调用。",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "检索关键词，尽量贴近用户问题"}},
            "required": ["query"],
        },
    },
    {
        "name": "reply_answer",
        "description": "把答案直接回复到话题（用于问题清晰且知识库有可靠依据的情况）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "answer": {"type": "string", "description": "给用户的回答，简洁可执行"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "依据来源，如 faq.md#退款政策",
                },
            },
            "required": ["answer", "confidence"],
        },
    },
    {
        "name": "escalate",
        "description": "转人工：标记工单需人工处理、@值班同学，并附上草拟答案供参考。",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "为什么需要人工"},
                "draft_answer": {"type": "string", "description": "给人工参考的草稿，可空"},
            },
            "required": ["reason"],
        },
    },
    {
        "name": "update_ticket",
        "description": "更新本工单的优先级/标签等元数据。",
        "input_schema": {
            "type": "object",
            "properties": {
                "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
]


def run(ticket: ticket_store.Ticket, user_text: str, chunks: list[kbmod.Chunk], responder) -> None:
    """对用户最新消息跑一轮 agent。responder 负责把回复/转人工落地。"""
    convo = "\n".join(f"{h['role']}: {h['text']}" for h in ticket.history[-10:])
    messages: list[anthropic.types.MessageParam] = [
        {
            "role": "user",
            "content": (
                f"【工单 #{ticket.thread_id} | 当前状态 {ticket.status} | 优先级 {ticket.priority}】\n"
                f"话题历史：\n{convo or '(无)'}\n\n"
                f"用户最新消息：{user_text}"
            ),
        }
    ]

    while True:
        res = client.messages.create(
            model="claude-opus-4-8",
            max_tokens=4000,
            thinking={"type": "adaptive"},
            system=SYSTEM,
            tools=TOOLS,
            messages=messages,
        )
        if res.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": res.content})
        results: list[anthropic.types.ToolResultBlockParam] = []
        for block in res.content:
            if block.type != "tool_use":
                continue
            out = _exec(block.name, block.input, ticket, responder, chunks)
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": out})
        messages.append({"role": "user", "content": results})


def _exec(name: str, inp: dict, ticket: ticket_store.Ticket, responder, chunks: list[kbmod.Chunk]) -> str:
    if name == "search_kb":
        hits = kbmod.retrieve(inp["query"], chunks, top_k=3)
        if not hits:
            return "知识库未检索到相关内容。"
        return "\n\n---\n\n".join(f"[来源: {c.source}]\n{c.text}" for c, _ in hits)

    if name == "reply_answer":
        responder.answer(ticket, inp["answer"], inp.get("sources", []))
        ticket.status = "answered"
        ticket.history.append({"role": "agent", "text": inp["answer"], "ts": time.time()})
        ticket_store.save(ticket)
        return f"已自动回复（confidence={inp['confidence']}）。"

    if name == "escalate":
        responder.escalate(ticket, inp.get("draft_answer", ""), inp["reason"])
        ticket.status = "escalated"
        ticket_store.save(ticket)
        return "已转人工。"

    if name == "update_ticket":
        if "priority" in inp:
            ticket.priority = inp["priority"]
        if "tags" in inp:
            ticket.tags = inp["tags"]
        ticket_store.save(ticket)
        return "工单元数据已更新。"

    return f"未知工具：{name}"
