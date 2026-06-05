"""
工单存储 —— 一个飞书话题(thread) = 一张工单。

键用 thread_id：事件回调里能 O(1) 找到话题对应的工单，并累积对话历史，
让 agent 能联系上下文回答（而不是每条消息孤立处理）。

设计沿用 Claude Code 源码 utils/tasks.ts 的思路：工单是持久实体，带状态机。
状态：pending → in_progress → answered / escalated → completed
精简版用 JSON 文件；生产换数据库（行级锁/事务）。
"""
import json
import os
import time
from dataclasses import dataclass, asdict, field

DIR = os.path.join(os.getcwd(), ".tickets")


@dataclass
class Ticket:
    thread_id: str                       # 飞书话题 ID = 工单主键
    chat_id: str
    subject: str
    status: str = "pending"              # pending|in_progress|answered|escalated|completed
    owner: str | None = None             # 处理人（转人工后填值班同学）
    requester: str | None = None         # 提问人 open_id
    priority: str = "normal"             # low|normal|high|urgent
    tags: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    history: list[dict] = field(default_factory=list)  # [{role, text, ts}]


def _path(thread_id: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in thread_id)
    return os.path.join(DIR, f"{safe}.json")


def get(thread_id: str) -> Ticket | None:
    p = _path(thread_id)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return Ticket(**json.load(f))


def save(t: Ticket) -> None:
    os.makedirs(DIR, exist_ok=True)
    t.updated_at = time.time()
    with open(_path(t.thread_id), "w", encoding="utf-8") as f:
        json.dump(asdict(t), f, ensure_ascii=False, indent=2)


def get_or_create(thread_id: str, chat_id: str, subject: str, requester: str | None = None) -> tuple[Ticket, bool]:
    t = get(thread_id)
    if t:
        return t, False
    t = Ticket(thread_id=thread_id, chat_id=chat_id, subject=subject[:60], requester=requester)
    save(t)
    return t, True
