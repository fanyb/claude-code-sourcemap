# 飞书话题群工单 Agent（Python · 自建 md 知识库 · 分级回复）

一个可运行的最小骨架：**飞书话题群里每个话题(thread) = 一张工单**，agent 自动
分析问题、检索你自建的 markdown 知识库、按「简单自动答 / 复杂转人工」分级回复。

## 整体架构

```
                  ┌─────────────────────────────────────────────┐
飞书话题群         │  agent.run()  (Claude opus-4-8 手动工具循环)  │
  │ 新消息          │                                             │
  ▼ 事件回调        │   1. search_kb  ── 检索 markdown 知识库       │
长连接(WebSocket) ─▶│   2. 分析 + 分级判断                          │
  │                │   3a. reply_answer  ─┐  简单且有据 → 自动答    │
  │ thread_id      │   3b. escalate      ─┘  复杂/高风险 → 转人工   │
  ▼ =工单主键      │   (update_ticket 维护优先级/标签/状态)        │
工单存储(.tickets) └─────────────────┬───────────────────────────┘
  (含话题历史)                        │ responder
                                     ▼
                       reply_in_thread 回到同一话题 / @值班同学
```

模块：
| 文件 | 职责 |
|------|------|
| `app/kb.py` | 加载 `kb/*.md`、按 `## 标题`切块、字符 n-gram 检索（对中文友好、零依赖）|
| `app/tickets.py` | 工单存储，**按 thread_id 主键**，累积话题历史供 agent 联系上下文 |
| `app/agent.py` | Claude 工具循环 + 4 个工具 + 分级判据（system prompt）|
| `app/feishu.py` | 飞书回复落地（`reply_in_thread` 留在话题内 / 转人工 @ 人）|
| `app/main.py` | 长连接监听话题群消息，每条消息驱动一次 agent |
| `app/cli.py` | 不接飞书的命令行测试 |

## 第一步：先不接飞书，命令行调通

```bash
cd docs/ticket-agent/feishu-skeleton
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
python -m app.cli
```

试着问：
- `7天没到货还能退款吗` → 命中 `faq.md#退款政策`，**自动回答**
- `我的订单 A240 多扣了钱要退款` → 涉及订单/金钱 → **转人工**（附草稿）
- `你们支持货到付款吗` → 知识库查不到 → **转人工**

把 `kb/` 里换成你自己的 md，把判据/话术在 `app/agent.py` 的 `SYSTEM` 里调到满意。

## 第二步：接入飞书

1. **建应用**：[飞书开放平台](https://open.feishu.cn) → 创建企业自建应用，拿到
   `App ID` / `App Secret`。
2. **加权限**（权限管理）：至少开
   - `im:message`（读取消息）
   - `im:message:send_as_bot`（以应用身份发消息）
   - 读取群信息相关权限（按需）
3. **订阅事件**（事件与回调 → 选**长连接**模式，无需公网地址）：
   订阅 `im.message.receive_v1`（接收消息）。
4. **开启话题群**：在目标群「设置」里开启**话题模式**，并把应用机器人拉进群。
   > 群里机器人默认可能只在被 `@` 时收到消息——若想接管整个话题，在事件配置/群设置里
   > 调整，或保留「@机器人才处理」的策略（在 `on_message` 里加 @ 判断即可）。
5. **跑起来**：
   ```bash
   export FEISHU_APP_ID=cli_xxx
   export FEISHU_APP_SECRET=xxx
   export FEISHU_HUMAN_OPEN_ID=ou_xxx   # 转人工时 @ 的值班同学（可选）
   export ANTHROPIC_API_KEY=sk-ant-...
   python -m app.main
   ```

## 知识库怎么写得检索命中率高（重点）

- 一个问题/一个主题写成一个 `## 小节`，**标题用用户会问的问法**（如「退款政策」「账号无法登录怎么办」）。
- 内容写清楚、可执行；agent 会原样作为依据并标注来源。
- 这套骨架用字符 n-gram 检索，**适合中小知识库（几十~几百块）**。规模变大或要语义匹配时：

| 升级方向 | 怎么做 |
|----------|--------|
| 语义检索（用户问法≠文档措辞）| 把 `kb.retrieve()` 换成向量检索：**Voyage AI** 做 embedding（Anthropic 推荐，中文好）+ 向量库（Chroma/pgvector/Qdrant）|
| 中文分词 + BM25 | jieba 分词 + `rank_bm25`，作为中间档 |
| 知识库很小(< ~5万 token) | 干脆不检索：整库塞进 system，用 **prompt caching** 缓存，质量最高 |

## 接下来可加（对照 ../01、../02 设计文档）

- **多轮澄清**：转人工前先让 agent 追问一句补充信息（已有话题历史，天然支持多轮）。
- **人工确认模式**：把 `escalate` 改成发到内部群+卡片，人工点确认后再发客户（最稳）。
- **SLA 超时**：定时扫 `.tickets/` 里 `escalated/in_progress` 超时的工单，提醒/升级。
- **去重持久化**：`main.py` 的 `_seen` 换 Redis（带 TTL），防重启后重复处理。
- **图片/文件消息**：扩展 `on_message` 处理 `image`/`file`，截图类问题接多模态。

> 这是单 agent 形态，足以覆盖「话题群里自动答 + 复杂转人工」。要拆成调度员+多专员
> 并行处理，参考 `../02-dispatch-sequence.md`。
