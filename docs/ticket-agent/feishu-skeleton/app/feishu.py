"""
飞书接入层：用「触发消息的 message_id」回复到同一话题，并支持转人工 @ 人。

依赖飞书官方 Python SDK：lark-oapi。
Responder 每条事件创建一个（绑定本条消息的 message_id），交给 agent 调用。
"""
import json
import os

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

APP_ID = os.environ.get("FEISHU_APP_ID", "")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET", "")
# 值班同学 open_id，用于转人工时 @TA（多个可自行扩展）
HUMAN_OPEN_ID = os.environ.get("FEISHU_HUMAN_OPEN_ID", "")

_client = lark.Client.builder().app_id(APP_ID).app_secret(APP_SECRET).build()


class FeishuResponder:
    """把 agent 的决定落地到飞书话题。每条触发消息构造一个实例。"""

    def __init__(self, message_id: str):
        self.message_id = message_id

    def answer(self, ticket, text: str, sources: list[str]) -> None:
        body = text
        if sources:
            body += "\n\n依据：" + "、".join(sources)
        self._reply(body)

    def escalate(self, ticket, draft: str, reason: str) -> None:
        at = f'<at user_id="{HUMAN_OPEN_ID}"></at> ' if HUMAN_OPEN_ID else ""
        body = f"{at}【需人工处理】{reason}"
        if draft:
            body += f"\n\n参考草稿：\n{draft}"
        self._reply(body)

    def _reply(self, text: str) -> None:
        req = (
            ReplyMessageRequest.builder()
            .message_id(self.message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .content(json.dumps({"text": text}, ensure_ascii=False))
                .msg_type("text")
                .reply_in_thread(True)  # 留在同一话题里
                .build()
            )
            .build()
        )
        resp = _client.im.v1.message.reply(req)
        if not resp.success():
            lark.logger.error(f"飞书回复失败: code={resp.code} msg={resp.msg}")
