"""
入口：长连接监听飞书话题群消息，每条消息驱动一次 agent。

长连接(WebSocket)模式无需公网回调地址，本地/内网就能跑通，适合起步。
运行：  python -m app.main   （需先配好 FEISHU_APP_ID / FEISHU_APP_SECRET / ANTHROPIC_API_KEY）
"""
import json
import os
import time

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from . import agent
from . import kb as kbmod
from . import tickets as ticket_store
from .feishu import APP_ID, APP_SECRET, FeishuResponder

KB_DIR = os.path.join(os.path.dirname(__file__), "..", "kb")
CHUNKS = kbmod.load_chunks(KB_DIR)

# 简单去重：飞书可能重投事件，按 message_id 去重（生产换 Redis/TTL）
_seen: set[str] = set()


def on_message(data: P2ImMessageReceiveV1) -> None:
    msg = data.event.message
    if msg.message_id in _seen:
        return
    _seen.add(msg.message_id)

    # 只处理文本消息（图片/文件等可后续扩展）
    if msg.message_type != "text":
        return
    # 话题模式下消息带 thread_id；没开话题模式则退化为按单条消息
    thread_id = msg.thread_id or msg.message_id
    try:
        text = json.loads(msg.content).get("text", "").strip()
    except (json.JSONDecodeError, TypeError):
        return
    if not text:
        return

    sender = None
    if data.event.sender and data.event.sender.sender_id:
        sender = data.event.sender.sender_id.open_id

    ticket, _created = ticket_store.get_or_create(
        thread_id, msg.chat_id, subject=text, requester=sender
    )
    ticket.history.append({"role": "user", "text": text, "ts": time.time()})
    # 用户在已答/已转人工的话题里追问 → 重新激活工单
    if ticket.status in ("answered", "escalated", "completed"):
        ticket.status = "in_progress"
    ticket_store.save(ticket)

    responder = FeishuResponder(message_id=msg.message_id)
    try:
        agent.run(ticket, text, CHUNKS, responder)
    except Exception as e:  # 兜底：agent 异常时转人工，避免话题里没人理
        lark.logger.error(f"agent 异常: {e}")
        responder.escalate(ticket, "", f"自动处理出错，请人工跟进：{e}")
        ticket.status = "escalated"
        ticket_store.save(ticket)


def main() -> None:
    print(f"已加载知识块 {len(CHUNKS)} 个，启动飞书长连接…")
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws = lark.ws.Client(APP_ID, APP_SECRET, event_handler=handler, log_level=lark.LogLevel.INFO)
    ws.start()  # 阻塞运行


if __name__ == "__main__":
    main()
