# X AI News

基于 Python 的 X 平台 AI 新闻采集、筛选、聚合、日报与 Telegram 助手。

## 1. 项目简介与功能说明

### 1.1 项目目标

本项目用于持续跟踪 X 平台上的 AI 新闻。程序每 30 分钟扫描指定账号和关键词，保存推文原始快照，利用大语言模型完成摘要、质量评估、跨扫描去重和同一新闻事件聚合，最终输出最近 24 小时的结构化日报。

系统同时提供 Telegram 服务，可手动或定时发送日报，并支持带长短期记忆的 AI 聊天。

### 1.2 数据来源

默认关注账号：

```text
OpenAI, AnthropicAI, GoogleDeepMind, MetaAI,
ylecun, kaborhning, swaborhkaran
```

默认搜索关键词：

```text
AI, LLM, GPT, Claude, Gemini, 大模型
```

账号、关键词、扫描周期和筛选阈值可在 `config/scanner.yaml` 中修改。

### 1.3 主要功能

- 通过 RapidAPI Twitter API45 获取账号时间线和关键词搜索结果。
- 支持最近 24 小时等时间范围、分页、并发、超时和自动重试。
- 每轮保存账号推文，并从全部关键词候选中选出综合热度前 30 条。
- 保存发布者、发布时间、正文、摘要、点赞、转发、评论、引用、收藏、浏览量及相关链接。
- 在任何 AI 处理之前保存原始推文，模型失败时不会丢失采集数据。
- 使用 LLM 生成中文摘要、新闻分类、AI 相关度和内容质量评分。
- 过滤广告、引流、非 AI 新闻和低质量内容，但不删除原始记录。
- 按 `tweet_id` 执行跨扫描精确去重，按语义键和正文相似度聚合同一新闻事件。
- 生成 Markdown、JSON、HTML 和 Telegram 文本报告。
- Telegram 支持日报时间配置、手动发送、AI 聊天、短期会话和显式长期记忆。
- 记录 RapidAPI 套餐余量，低于保护值时暂停下一轮扫描。

### 1.4 处理流程

```text
账号时间线 ─┐
             ├→ X API 采集 → 标准化 → SQLite 原始快照
关键词搜索 ─┘                           ↓
                              LLM 摘要与质量评分
                                      ↓
                         过滤 → 跨扫描去重 → 事件聚合
                                      ↓
                         近24小时结构化报告 → Telegram
```

### 1.5 默认扫描规则

| 配置 | 默认值 |
|---|---:|
| 扫描周期 | 30 分钟 |
| 推文时间范围 | 最近 24 小时 |
| 账号时间线 | 每个账号 1 页 |
| 关键词搜索 | 每个关键词 2 页 |
| 关键词热榜 | 综合前 30 条 |
| AI 相关度阈值 | 60 |
| AI 质量阈值 | 55 |
| 新闻事件窗口 | 7 天 |
| 语义键相似度阈值 | 92 |
| 正文相似度阈值 | 97 |
| RapidAPI 最低余量保护 | 50 |

## 2. 环境配置与运行方法

### 2.1 环境要求

- Windows、Linux 或 macOS
- Python 3.12–3.14
- [uv](https://docs.astral.sh/uv/) 包管理器
- RapidAPI Twitter API45 Key
- OpenAI 兼容的 LLM API；也可使用 Claude Agent SDK 支持的模型
- 可选：Telegram Bot Token

### 2.2 安装依赖

进入项目目录：

```powershell
cd C:\Users\XJY\Desktop\x_news_get
uv sync --dev
```

创建本地配置文件：

```powershell
Copy-Item .env.example .env
```

`uv sync` 会根据 `pyproject.toml` 和 `uv.lock` 创建 `.venv` 并安装锁定版本的依赖。

### 2.3 最小配置

只抓取、不调用 LLM 时，`.env` 至少需要：

```text
RAPIDAPI_KEY=your-rapidapi-key
```

启用 AI 摘要、筛选和语义聚合时，推荐配置：

```text
LLM_ENABLED=true
LLM_BASE_URL=https://your-provider.example/v1
LLM_API_KEY=your-llm-key
LLM_MODEL=your-model-name
```

使用火山方舟 Agent Plan 的 `/api/plan` 地址时，程序会为 LLM 处理自动补全其 OpenAI 兼容 `/v3` 路径。

### 2.4 执行扫描

执行一轮完整扫描和 AI 处理：

```powershell
uv run x-news-get scan-once --ai
```

常驻运行，每 30 分钟扫描一次：

```powershell
uv run x-news-get monitor --ai
```

只保存原始推文：

```powershell
uv run x-news-get scan-once --no-ai
uv run x-news-get monitor --no-ai
```

### 2.5 查看数据和补处理

查看最近一轮扫描：

```powershell
uv run x-news-get status
```

查看聚合后的新闻事件：

```powershell
uv run x-news-get events --limit 30
```

对已保存的扫描补做 LLM 处理：

```powershell
uv run x-news-get enrich-scan 1
```

单独调试关键词或账号接口：

```powershell
uv run x-news-get search "LLM" --hours 24 --pages 2 --type Top
uv run x-news-get timeline OpenAI --hours 168 --pages 5
```

单来源调试结果保存在 `data/raw/`，不会自动进入完整事件聚合流程。

### 2.6 生成日报

生成最近 24 小时 Markdown、JSON 和 HTML 报告：

```powershell
uv run x-news-get report
```

自定义时间、数量和格式：

```powershell
uv run x-news-get report --hours 24 --limit 30 --formats markdown,json,html
```

报告严格按照推文的 `published_at` 过滤时间范围。旧推文即使在新扫描中再次出现，也不会因为新的观测时间重新进入日报。

### 2.7 启动 Telegram 服务

在 `.env` 中增加：

```text
TELEGRAM_BOT_TOKEN=your-bot-token
TELEGRAM_USER_ID=your-private-chat-id
TELEGRAM_CHAT_ID=
TELEGRAM_DAILY_ENABLED=true
TELEGRAM_DAILY_TIME=09:00
TELEGRAM_REPORT_LIMIT=30
TELEGRAM_CHAT_MODEL=
```

- `TELEGRAM_USER_ID` 用于限制机器人使用者。
- `TELEGRAM_CHAT_ID` 留空时复用 `TELEGRAM_USER_ID`。
- `TELEGRAM_CHAT_MODEL` 留空时依次复用 `LLM_MODEL`、`CLAUDE_MODEL`。
- 日报时区使用 `APP_TIMEZONE`，默认 `Asia/Shanghai`。

启动：

```powershell
uv run x-news-get telegram
```

Telegram 命令：

| 命令 | 功能 |
|---|---|
| `/chat <问题>` | 和 AI 聊天；也可直接发送普通文字 |
| `/new` | 清除短期上下文，保留长期记忆 |
| `/remember <名称> <内容>` | 保存或更新长期记忆 |
| `/memories` | 查看长期记忆 |
| `/forget <名称>` | 删除指定长期记忆 |
| `/memory_status` | 查看长短期记忆状态 |
| `/ainews` | 立即发送最近 24 小时日报 |
| `/ainews_time 08:30` | 修改每日发送时间，立即生效 |
| `/ainews_on` | 启用自动日报 |
| `/ainews_off` | 暂停自动日报 |
| `/ainews_limit 30` | 设置日报最多事件数，范围 1–100 |
| `/ainews_status` | 查看日报设置 |
| `/chatid` | 查看当前聊天 ID |

短期记忆保存 Claude Agent SDK 会话 ID，程序重启后可以续聊。长期记忆只有在用户执行 `/remember` 时才会写入数据库。

### 2.8 推荐运行方式

采集和 Telegram 是两个独立的常驻进程，生产运行时分别启动：

```powershell
# 终端 1：持续抓取、筛选和聚合
uv run x-news-get monitor --ai

# 终端 2：AI 聊天和日报发送
uv run x-news-get telegram
```

两个进程共用 `data/x_ai_news.db`。同一个 Telegram Token 不要同时启动多个轮询实例。

### 2.9 测试与代码检查

```powershell
uv run pytest
uv run ruff check .
uv run mypy src tests
```

查看全部命令：

```powershell
uv run x-news-get --help
```

## 3. API Key 的获取与配置说明

### 3.1 RapidAPI Twitter API45

本项目使用 [Twitter API45 页面](https://rapidapi.com/alexanderxbx/api/twitter-api45/playground/apiendpoint_60ef828f-8249-4530-bf3d-0b0e7d08cfc8)提供的接口。

获取步骤：

1. 注册并登录 [RapidAPI](https://rapidapi.com/)。
2. 打开 Twitter API45 页面，在 Pricing 页面选择合适的免费或付费套餐并订阅。
3. 进入 Endpoints/Playground 页面，选择自己的 RapidAPI App。
4. 在代码示例中复制 `X-RapidAPI-Key`；也可以进入 Developer Dashboard → Apps → Authorization 查看应用 Key。
5. 将 Key 写入当前项目的 `.env`：

```text
RAPIDAPI_KEY=your-x-rapidapi-key
RAPIDAPI_HOST=twitter-api45.p.rapidapi.com
TWITTER_API_BASE_URL=https://twitter-api45.p.rapidapi.com
```

RapidAPI 官方说明：[API Keys / Key Rotation](https://docs.rapidapi.com/docs/keys-and-key-rotation)。如果 Key 泄露，应在 Dashboard 中创建新 Key、更新 `.env`，再删除旧 Key。

### 3.2 LLM API Key

项目优先使用兼容 OpenAI Chat Completions 协议的模型服务。获取方式由模型服务商决定，通常流程为：

1. 登录模型服务商的开发者控制台。
2. 开通模型或 Agent Plan 服务。
3. 创建 API Key，并确认可用的 Base URL 和模型名称。
4. 写入 `.env`：

```text
LLM_ENABLED=true
LLM_BASE_URL=https://provider.example/v1
LLM_API_KEY=your-provider-api-key
LLM_MODEL=provider-model-name
```

三项必须对应同一个服务商，模型名必须与该服务实际支持的名称完全一致。

项目也保留 Claude Agent SDK 处理器。直接使用 Anthropic API 时，可在 [Anthropic Console](https://console.anthropic.com/) 创建专用 API Key，并参考 [Claude Agent SDK 官方文档](https://code.claude.com/docs/en/agent-sdk/overview)完成认证。示例配置：

```text
CLAUDE_ENABLED=true
CLAUDE_MODEL=your-claude-model
ANTHROPIC_API_KEY=your-anthropic-api-key
```

### 3.3 Telegram Bot Token

获取步骤：

1. 在 Telegram 中打开官方 [@BotFather](https://t.me/BotFather)。
2. 发送 `/newbot`。
3. 按提示设置机器人名称和用户名。
4. 保存 BotFather 返回的 Token。
5. 写入 `.env`：

```text
TELEGRAM_BOT_TOKEN=your-bot-token
```

Telegram 官方教程：[From BotFather to Hello World](https://core.telegram.org/bots/tutorial)。Token 等同于机器人密码，任何获得 Token 的人都能控制机器人；泄露后应立即通过 BotFather 撤销并重新生成。

首次不知道自己的聊天 ID 时，可以暂时留空 `TELEGRAM_USER_ID`，启动机器人并向它发送 `/chatid`；取得 ID 后写回 `.env` 并重启服务：

```text
TELEGRAM_USER_ID=123456789
```

### 3.4 密钥安全要求

- 所有真实 Key 只保存在 `.env`，不要写进源码、README、截图或提交记录。
- `.env` 已在 `.gitignore` 中排除；提交代码前仍应检查 `git status`。
- 测试和日志不得输出完整 Key。
- 不同项目尽量使用独立 Key，便于统计、限额和吊销。
- 怀疑泄露时立即轮换 Key，不要只删除本地文件。

## 4. 项目结构与代码说明

### 4.1 目录结构

```text
x_news_get/
├─ config/
│  └─ scanner.yaml                 # 账号、关键词、周期、阈值和额度保护
├─ src/x_news_get/
│  ├─ __main__.py                  # python -m x_news_get 入口
│  ├─ cli.py                       # Typer 命令行入口
│  ├─ settings.py                  # .env 配置与校验
│  ├─ scanner_config.py            # YAML 扫描规则模型
│  ├─ scanner.py                   # 单轮扫描与持续监控协调
│  ├─ models.py                    # 推文、指标、AI 结果数据模型
│  ├─ processing.py                # 过滤、精确去重和语义事件聚合
│  ├─ reports.py                   # Markdown/JSON/HTML/Telegram 报告
│  ├─ assistant.py                 # Claude 聊天及长短期记忆
│  ├─ telegram_bot.py              # Telegram 命令与动态日报调度
│  ├─ clients/
│  │  └─ twitter_api45.py          # HTTP、认证、重试、限流和响应解析
│  ├─ collectors/
│  │  └─ x_api.py                  # 账号与关键词采集逻辑
│  ├─ ai/
│  │  ├─ openai_compatible.py      # OpenAI 兼容 LLM 结构化处理
│  │  ├─ claude_processor.py       # Claude Agent SDK 后备处理器
│  │  └─ types.py                  # AI 处理器协议和返回类型
│  └─ storage/
│     ├─ database.py               # SQLAlchemy 表结构和数据库访问
│     └─ json_store.py             # 单来源原始 JSON 输出
├─ tests/                          # 采集、解析、处理、报告、聊天和调度测试
├─ data/                           # SQLite 与原始调试数据，运行时生成
├─ reports/                        # 日报文件，运行时生成
├─ .env.example                    # 环境变量模板
├─ pyproject.toml                  # 项目元数据、依赖和工具配置
└─ uv.lock                         # uv 依赖锁文件
```

### 4.2 核心模块说明

| 模块 | 主要职责 |
|---|---|
| `cli.py` | 组装配置、数据库、采集器和 AI 处理器，对外提供全部命令 |
| `twitter_api45.py` | 调用 RapidAPI，处理不同响应结构、分页、429、5xx 和套餐余量 |
| `x_api.py` | 按账号和关键词采集，执行时间过滤和标准化 |
| `scanner.py` | 协调完整扫描，保证“先落库、后 AI 处理” |
| `openai_compatible.py` | 批量请求 LLM，验证结构化 JSON，并拆分重试失败批次 |
| `processing.py` | 应用评分阈值、跨扫描精确去重和同事件语义聚合 |
| `database.py` | 保存不可变观测快照、AI 结果、事件、会话、记忆和日报设置 |
| `reports.py` | 从有效事件生成最近时间窗口内的多格式报告 |
| `assistant.py` | 使用无工具 Claude Agent SDK 聊天，持久化会话和显式记忆 |
| `telegram_bot.py` | 处理 Telegram 命令、发送文件和动态重调度日报 |

### 4.3 数据存储设计

主要 SQLite 表：

| 表 | 内容 |
|---|---|
| `scan_runs` | 每轮扫描状态、来源计数、AI 处理结果和错误摘要 |
| `source_scans` | 每个账号或关键词的页数、候选数、余量和错误 |
| `tweet_observations` | 每轮不可变推文快照、互动数据和 AI 字段 |
| `news_events` | 聚合后的新闻事件及代表记录 |
| `event_aliases` | 不同语义键到同一事件的映射 |
| `assistant_sessions` | Telegram 聊天到 Claude 会话 ID 的映射 |
| `assistant_memories` | 用户显式保存的长期记忆 |
| `daily_report_preferences` | 日报开关、时间、时区和数量设置 |

同一推文在不同扫描中会形成新的观测，以保留互动数据变化。重复记录不会物理删除，而是通过代表记录和事件关系进行逻辑去重。

### 4.4 关键设计原则

- **原始数据优先**：先保存推文，再调用 LLM，外部服务故障不影响已有数据。
- **结构化输出**：AI 结果经过 Pydantic 校验，不直接信任自由文本。
- **可追溯去重**：保留重复观测和关联关系，方便审计和分析热度变化。
- **滚动时间报告**：日报按发布时间而非扫描时间过滤。
- **最小权限聊天**：Telegram 中的 Claude Agent SDK 禁用文件、命令、网络和 MCP 工具。
- **显式长期记忆**：普通聊天不会自动永久保存，只有 `/remember` 会写入长期记忆。

## 5. AI 辅助编程过程总结

完整的阶段性提问、AI 回复摘要、个人决策和反思记录见 [`AI_CONVERSATION_RECORD.md`](AI_CONVERSATION_RECORD.md)。

### 5.1 AI 参与的开发阶段

1. **需求拆解**
   - 将“每日 AI 新闻”拆分为采集、持久化、AI 处理、去重聚合、报告和通信六个子系统。
   - 明确每 30 分钟扫描、最近 24 小时报告、关键词热榜前 30 条等边界。

2. **技术路线设计**
   - 选择 Python、uv、httpx、Pydantic、SQLAlchemy、Typer 和 python-telegram-bot。
   - 将 RapidAPI 访问封装为 Client/Collector 两层，降低第三方响应变化对业务代码的影响。

3. **数据模型与存储实现**
   - 设计扫描、来源、推文观测、新闻事件和事件别名表。
   - 采用不可变观测快照保存互动数据变化，并保留完整原始响应用于排错。

4. **LLM 处理与提示词设计**
   - 约束模型返回中文摘要、分类、相关度、质量分和稳定事件键。
   - 将推文视为不可信输入，避免执行推文中可能出现的提示注入内容。
   - 增加 JSON Schema/Pydantic 校验、批次拆分和失败重试。

5. **去重和事件聚合**
   - 先使用 `tweet_id` 完成确定性的跨扫描去重。
   - 再结合 LLM 事件键、模糊相似度和时间窗口聚合同一新闻的不同转述。

6. **报告与 Telegram 集成**
   - 生成 Markdown、JSON、HTML 和适合 Telegram 的摘要。
   - 加入日报时间配置、启停控制、重试发送、短期会话和显式长期记忆。

7. **测试和质量保障**
   - 使用模拟 HTTP/SDK 返回验证 API 解析、限流、结构化 AI 输出、去重、报告和调度。
   - 使用 pytest、Ruff 和严格 mypy 检查行为、代码规范和类型安全。

### 5.2 AI 辅助带来的价值

- 快速把自然语言需求转换为可执行的模块边界和数据结构。
- 为第三方 API 的多种可能响应格式补充防御性解析。
- 辅助生成测试样例，覆盖认证错误、限流、重复推文、模型漏项和时间边界。
- 在多次需求调整中同步修改代码、测试、配置模板和文档。
- 帮助发现“按观测时间生成日报会重复出现旧新闻”等业务逻辑问题。

### 5.3 人工确认与修正

AI 生成的方案和代码没有直接作为最终结果使用，而是经过以下人工或实际运行验证：

- 使用真实 Twitter API45 响应检查字段映射和分页行为。
- 根据 RapidAPI 套餐限制调整页数、周期和最低余量保护值。
- 使用真实配置验证 LLM 和 Telegram 连接，但避免在日志中打印密钥。
- 检查日报是否严格使用最近 24 小时发布时间。
- 保留人工可调整的评分阈值，避免把模型判断当作不可修改的事实。
- 对所有模块运行自动测试、代码规范和类型检查。

### 5.4 经验与后续改进

- 第三方 X API 的响应结构可能变化，应持续保留原始响应并增加解析回归样例。
- LLM 质量评分具有主观性，应根据实际日报效果定期调整提示词和阈值。
- 当前语义聚合使用事件键和字符串相似度，后续可加入向量嵌入提高多语言事件召回率。
- SQLite 适合单机部署；多实例高并发运行时可迁移到 PostgreSQL，并加入分布式任务锁。
- Telegram 轮询需要进程常驻，生产环境可增加 Windows 服务、systemd、Docker 或进程守护配置。
- 后续可增加 Web 管理界面、日报订阅者管理、事件人工合并/拆分和运行指标监控。

## 6. 常见问题

### 缺少 `TELEGRAM_BOT_TOKEN`

确认变量写在当前项目的 `.env` 中，然后停止并重新启动 Telegram 服务。

### Telegram 没有自动发送日报

确认 Telegram 服务持续运行，并通过 `/ainews_status` 检查开关、时间、时区和聊天 ID。可以先使用 `/ainews` 验证手动发送。

### 日报为空

先使用 `status` 检查最近扫描，再确认 LLM 是否保留了有效新闻事件。日报只统计推文发布时间位于最近 24 小时的内容。

### Telegram 出现轮询冲突

同一个 Bot Token 同时只能有一个轮询实例。停止其他实例后重新运行 `uv run x-news-get telegram`。

### LLM 失败是否会丢失推文

不会。程序先保存原始观测，再执行 LLM；认证、网络、解析或模型调用失败只会记录错误状态。
