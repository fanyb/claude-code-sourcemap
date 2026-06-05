"""
命令行测试：不接飞书，直接验证「分析 + 检索 + 分级回复」是否符合预期。

运行：  python -m app.cli   （只需 ANTHROPIC_API_KEY）
先用它把知识库内容、判据、回答质量调好，再接飞书。
"""
import os
import time

from . import agent
from . import kb as kbmod
from . import tickets as ticket_store

KB_DIR = os.path.join(os.path.dirname(__file__), "..", "kb")


class PrintResponder:
    """把回复打印到终端，替代飞书。"""

    def answer(self, ticket, text: str, sources: list[str]) -> None:
        print(f"\n🤖 [自动回复 → 话题 {ticket.thread_id}]\n{text}")
        if sources:
            print("依据：" + "、".join(sources))

    def escalate(self, ticket, draft: str, reason: str) -> None:
        print(f"\n🙋 [转人工 → 话题 {ticket.thread_id}] 原因：{reason}")
        if draft:
            print(f"参考草稿：\n{draft}")


def main() -> None:
    chunks = kbmod.load_chunks(KB_DIR)
    print(f"已加载知识块 {len(chunks)} 个。输入问题测试（Ctrl-C 退出）。")
    thread = "cli-thread-1"
    while True:
        try:
            q = input("\n用户> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q:
            continue
        ticket, _ = ticket_store.get_or_create(thread, "cli-chat", subject=q)
        ticket.history.append({"role": "user", "text": q, "ts": time.time()})
        ticket_store.save(ticket)
        agent.run(ticket, q, chunks, PrintResponder())


if __name__ == "__main__":
    main()
