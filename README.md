# Vibe Coding Report

每天自动分析你的 Claude Code / Codex 对话历史，生成 AI 教练日报，发送到飞书。

## 它能做什么？

你每天用 Claude Code 写代码，产生大量对话。这个工具会：

1. **读取对话** — 自动扫描 `~/.claude/` 和 `~/.codex/` 下的会话记录
2. **AI 分析** — 用 LLM 分析你的编码习惯、prompt 质量、工作流效率
3. **搜索资源** — 通过 Exa 搜索引擎推荐相关技术文章
4. **探索技能** — SkillScout 智能体自动搜索适合你的 Claude Code Skills 和 MCP Servers
5. **生成报告** — 输出一份结构化的飞书文档，包含改进建议和推荐资源

## 架构

```
        ConversationReader
        (读取 CC/Codex JSONL)
               │
        ┌──────┴──────┐
        ▼              ▼
     Worker A        Worker B
    (分析师)       (SkillScout)
        │              │
  对话分析 + Exa    npx skills find
  prompt 建议       npm search
  工作流改进        技能推荐
        │              │
        └──────┬──────┘
               ▼
        合并生成 Markdown
               │
               ▼
        飞书文档 + 群通知
```

两个 Worker **并行执行**，Worker B 拥有独立终端，能自主运行命令搜索技能。

## 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/tidego/vibe-coding-report.git
cd vibe-coding-report
```

### 2. 安装依赖

```bash
pip install -r requirements.txt
```

### 3. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`，填入必要的配置：

```bash
# 飞书应用（必填）
FEISHU_APP_ID=your_app_id          # 飞书自建应用 App ID
FEISHU_APP_SECRET=your_app_secret  # 飞书自建应用 App Secret
FEISHU_CHAT_ID=your_chat_id        # 接收通知的群聊 ID

# LLM API（必填，支持 OpenAI 兼容接口）
LLM_API_KEY=your_api_key
LLM_BASE_URL=https://api.openai.com  # 或其他兼容的 API 地址

# Exa 搜索（可选，增强搜索推荐）
EXA_API_KEY=your_exa_key
```

### 4. 运行一次试试

```bash
python main.py review
```

这会分析你最近一天的对话，生成报告并发送到飞书。

## 所有命令

| 命令 | 说明 |
|------|------|
| `python main.py review` | 立即生成一次日报 |
| `python main.py report --once` | 同上（launchd 使用此命令） |
| `python main.py report` | 启动定时循环，每天自动执行 |
| `python main.py history` | 查看今天的对话记录 |
| `python main.py test-bot` | 发送测试消息到飞书群 |
| `python main.py install` | 安装 macOS 定时任务（每天自动跑） |
| `python main.py uninstall` | 卸载定时任务 |

## 设置每天自动执行（macOS）

一行命令搞定：

```bash
python main.py install
```

这会安装一个 launchd 定时任务，**每天凌晨 00:00 自动唤醒**，生成日报后退出，不常驻内存。

查看日志：

```bash
# 标准输出
cat ~/vibe-coding-report/logs/report.log

# 错误日志
cat ~/vibe-coding-report/logs/report.err
```

卸载：

```bash
python main.py uninstall
```

## 其他部署方式

### Linux (cron)

```bash
# 编辑 crontab
crontab -e

# 添加（每天 0:00 执行）
0 0 * * * cd /path/to/vibe-coding-report && /usr/bin/python3 main.py report --once >> logs/report.log 2>&1
```

### Linux (systemd timer)

```ini
# /etc/systemd/user/vibe-coding-report.timer
[Unit]
Description=Daily Vibe Coding Report

[Timer]
OnCalendar=*-*-* 00:00:00
Persistent=true

[Install]
WantedBy=timers.target
```

## 配置项说明

所有配置通过 `.env` 文件管理：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `REVIEW_SCHEDULE_HOUR` | `0` | 定时执行的小时 |
| `REVIEW_SCHEDULE_MINUTE` | `0` | 定时执行的分钟 |
| `REVIEW_LOOKBACK_DAYS` | `1` | 分析过去几天的对话 |
| `REVIEW_CHUNK_CONCURRENCY` | `3` | 并行分析的 chunk 数 |
| `REVIEW_FULL_REANALYZE` | `false` | 是否每次全量分析（默认增量） |
| `SKILL_SCOUT_ENABLED` | `true` | 是否启用技能探索 Worker |
| `SKILL_SCOUT_MAX_ROUNDS` | `5` | SkillScout 最大执行轮数 |
| `LLM_MAX_CONTEXT_TOKENS` | `60000` | LLM 上下文窗口大小 |

## 前置条件

- **Python 3.10+**
- **Claude Code** 或 **Codex** 已安装并使用过（需要有对话历史）
- **飞书自建应用**（需要文档和消息权限）
- **LLM API**（OpenAI 兼容接口）

## 报告包含什么？

一份完整的日报包含以下板块：

- **对话分析** — 每段对话的摘要、你的 prompt 质量评价
- **Prompt 优化建议** — 如何写出更好的 prompt
- **工作流改进** — 开发流程的优化建议
- **代码观察** — 代码模式和质量分析
- **推荐资源** — 相关技术文章（通过 Exa 搜索）
- **交叉洞察** — 多段对话之间的关联分析
- **推荐 Skills** — 适合你工作主题的 Claude Code Skills 和 MCP Servers

## 项目结构

```
vibe-coding-report/
├── main.py                # CLI 入口
├── config.py              # 环境变量配置
├── agents/
│   ├── base.py            # Agent 基类（LLM → 命令 → LLM 循环）
│   └── skill_scout.py     # 技能探索智能体
├── services/
│   ├── review_service.py  # 主编排器（并行 Worker A + B）
│   ├── llm_service.py     # LLM 分析接口
│   ├── conversation_reader.py  # 读取会话历史
│   ├── search_service.py  # Exa 网络搜索
│   ├── feishu_doc_service.py   # 飞书文档创建
│   ├── feishu_bot_service.py   # 飞书消息通知
│   └── prompts/           # 各环节的 System Prompt
└── utils/
    ├── sandbox.py         # 只读命令沙箱
    ├── cleanup.py         # 每日清理
    ├── logger.py          # 结构化日志
    ├── rate_limiter.py    # 请求限流
    └── retry.py           # 重试机制
```

## License

MIT
