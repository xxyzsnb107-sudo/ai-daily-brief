# 个人定制版 AI 每日精简情报（AI Daily Brief）

零服务器运行、强个人画像定制的每日 AI 情报筛选与微信推送工具：通过 GitHub Actions 自动拉取 `aihot.news` 官方只读接口与综合新闻 RSS 数据，调用 OpenAI 兼容大模型按你的个人背景与目标做激进降噪，并通过 PushPlus 推送到个人微信（由 cron-job.org 每天北京时间 **09:00** 准点调用 `workflow_dispatch` 触发）。

## 项目结构

```text
ai-daily-brief/
├── .github/workflows/
│   └── daily_brief.yml        # GitHub Actions 定时任务（每天北京时间 09:07 + 手动触发）
├── config/
│   └── profile_prompt.md      # 你的个人画像、筛选标准、黑名单与输出模板（随时可改）
├── src/ai_daily_brief/
│   ├── config.py              # 环境变量加载与校验
│   ├── fetcher.py             # 对接 aihot.news 官方 /api/v1 接口 + URL/标题去重合并
│   ├── summarizer.py          # 调用 OpenAI 兼容大模型执行筛选与重排
│   ├── notifier.py            # 通知渠道抽象（默认 PushPlus，方便扩展 WxPusher / 企业微信）
│   └── main.py                # CLI 主入口（--fetch-only / --dry-run / 正式推送）
├── tests/
│   └── test_pipeline.py       # 离线 pytest 单元测试
├── .env.example               # 环境变量模板
└── pyproject.toml             # uv 依赖配置（极简依赖：httpx + python-dotenv）
```

## 快速开始（本地端到端测试）

1. 复制 `.env.example` 为 `.env`，填入 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 和 `PUSHPLUS_TOKEN`。
2. 同步依赖：
   ```bash
   uv sync
   ```
3. 分步验证：
   ```bash
   # 第一步：仅测试拉取 aihot.news 官方接口与去重（无需任何 Key）
   uv run python -m ai_daily_brief.main --fetch-only

   # 第二步：拉取 + 调用大模型筛选，仅打印到终端（不发微信）
   uv run python -m ai_daily_brief.main --dry-run

   # 第三步：完整端到端运行并推送微信
   uv run python -m ai_daily_brief.main
   ```

## GitHub Actions 自动运行配置

将项目推送到你的 GitHub 仓库（建议设为 Private 私有仓库）后，打开 `Settings -> Secrets and variables -> Actions -> New repository secret` 添加以下变量：

- **必填（4 项）**：
  - `LLM_BASE_URL`
  - `LLM_API_KEY`
  - `LLM_MODEL`
  - `PUSHPLUS_TOKEN`
- **可选**：
  - `PUSHPLUS_TOPIC`（留空推个人微信）
  - `LLM_TEMPERATURE`（默认 `0.2`）
  - `LLM_MAX_TOKENS`（默认 `12000`）

配置完成后，可在仓库 `Actions` 页面点击 `AI 每日精简情报定时推送 -> Run workflow` 立即手动触发一次验证。

## 个性化微调与渠道扩展

- **修改筛选偏好**：直接编辑 [config/profile_prompt.md](config/profile_prompt.md) 提交即可，无需改动任何 Python 代码。
- **更换推送渠道**：在 `src/ai_daily_brief/notifier.py` 继承 `BaseNotifier` 实现新渠道并在 `create_notifier` 注册即可。
