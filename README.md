# 个人定制版每日精简情报（AI Daily Brief）

零服务器运行、强个人画像定制、**强制大白话输出**的每日精简情报系统：每天北京时间 **08:30** 通过 `cron-job.org` 准点触发 GitHub Actions，自动拉取 `aihot.news` 官方只读接口与多路中文综合新闻 RSS，经多维去重合并后调用 OpenAI 兼容大模型（默认 DeepSeek）按个人背景做激进降噪，并通过 PushPlus 推送到个人微信。

---

## 一、整体架构与数据链路

```text
[cron-job.org 定时触发] (每天北京时间 08:30，HTTP POST)
        │
        ▼
[GitHub Actions (workflow_dispatch)]
        │
        ├─ 1. 数据拉取（零自写爬虫）
        │    ├─ aihot.news 官方 /api/v1/hot-topics（AI 圈全网热点 Top 10）
        │    ├─ aihot.news 官方 /api/v1/dailies/latest（今日 AI 日报）
        │    ├─ aihot.news 官方 /api/v1/items?mode=selected（24h 编辑精选）
        │    ├─ aihot.news 官方 /api/v1/items?mode=all（24h X/Twitter 原帖补充）
        │    └─ 5 路免鉴权中文综合新闻 RSS（财经、科技产业、新赛道就业、政策大事、头条）
        │
        ├─ 2. 三层去重合并
        │    └─ 归一化 URL + 归一化精确标题 + 字符 2-gram 模糊相似度（合并换词转述）
        │
        ├─ 3. 大模型激进降噪与「说人话」重排
        │    └─ 读取 config/profile_prompt.md（支持 PROFILE_PROMPT_CONTENT 密钥覆盖）
        │       输出四大板块：行业风口与就业机会 / AI 工程与跳槽硬货 / 全网震撼大事与政策 / X 高热神帖
        │
        └─ 4. 微信推送
             └─ BaseNotifier 抽象层 -> PushPlusNotifier（Markdown 渲染推送到个人微信）
```

---

## 二、目录结构

```text
ai-daily-brief/
├── .github/workflows/
│   └── daily_brief.yml        # GitHub Actions 流水线（workflow_dispatch 触发）
├── config/
│   └── profile_prompt.md      # 个人画像、四大板块标准、黑名单、大白话规则与输出模板
├── src/ai_daily_brief/
│   ├── config.py              # 环境变量与 .env 加载校验
│   ├── fetcher.py             # aihot.news 官方 API + 综合新闻 RSS 拉取与三层去重合并
│   ├── summarizer.py          # OpenAI 兼容接口调用、思考模式控制、Token 日志与截断防护
│   ├── notifier.py            # 通知渠道抽象基类 BaseNotifier 与 PushPlus 实现
│   └── main.py                # CLI 主入口（--fetch-only / --dry-run / 正式推送）
├── tests/
│   └── test_pipeline.py       # 离线 pytest 单元测试
├── .env.example               # 本地环境变量模板
├── pyproject.toml             # uv 依赖配置（极简依赖：httpx + python-dotenv）
└── uv.lock                    # 锁定依赖版本
```

---

## 三、从零完整搭建流程

### 第 1 步：准备大模型 API（以 DeepSeek 为例）

1. 打开 [DeepSeek 开放平台](https://platform.deepseek.com) 登录并按需充值（例如充值 10 元即可用很久）。
2. 在左侧菜单进入 **API keys → 创建 API key**，保存生成的 `sk-...`。
3. 推荐配置参数：
   - `LLM_BASE_URL`：`https://api.deepseek.com`
   - `LLM_MODEL`：`deepseek-flash`
   - `LLM_MAX_TOKENS`：`8192`
   - `LLM_THINKING_MODE`：`low`（轻度思考，兼顾去重筛选质量与省 Token）
4. **费用参考**：每天早上 08:30 属于 DeepSeek 闲时 5 折时段，按每天约 1.6–2 万输入 Token、6–7 千输出 Token（含轻度思考）估算，**单次成本约 4–5 分钱（每月约 1.4 元）**；若将 `LLM_THINKING_MODE` 改为 `disabled` 可进一步降至约 2.6 分钱/天。

> 本项目采用标准 OpenAI 兼容 `/chat/completions` 接口，只需修改 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 即可无缝切换 OpenAI、阿里云百炼、硅基流动等任意平台。

---

### 第 2 步：准备 PushPlus 微信推送 Token

1. 打开 [PushPlus 推送加官网](https://www.pushplus.plus) 微信扫码登录，并关注「pushplus 推送加」公众号。
2. 按页面提示完成实名认证（免费用户实名后微信渠道额度为 **200 次/天**，本项目每天仅推 1 次，日常使用免费）。
3. 进入 **发送消息 → 一对一消息**，复制你的 **Token**。

---

### 第 3 步：本地配置 `.env` 并端到端跑通测试

确保本机已安装 Python 3.11+ 和 `uv`：

```bash
# 1. 进入项目目录并安装依赖
cd ai-daily-brief
uv sync

# 2. 复制环境变量模板为 .env（.env 已在 .gitignore 中屏蔽，不会提交到 Git）
cp .env.example .env
```

编辑 `.env`，填入你的 4 个核心参数：
- `LLM_BASE_URL=https://api.deepseek.com`
- `LLM_API_KEY=sk-你的真实Key`
- `LLM_MODEL=deepseek-flash`
- `PUSHPLUS_TOKEN=你的PushPlusToken`

按顺序执行三步验证：

```bash
# 第一步：运行离线单元测试
uv run pytest -v

# 第二步：仅测试数据源拉取与去重（无需消耗大模型 Token）
uv run python -m ai_daily_brief.main --fetch-only

# 第三步：拉取 + 调用大模型筛选，仅在终端预览效果，不发微信
uv run python -m ai_daily_brief.main --dry-run

# 第四步：完整端到端运行并推送微信
uv run python -m ai_daily_brief.main
```

---

### 第 4 步：创建 GitHub 仓库并配置 Secrets

1. 在 GitHub 新建一个空仓库（建议设为 **Private 私有仓库**，不要勾选自带 README / `.gitignore`）。
2. 将本地代码推送到 GitHub：
   ```bash
   git init -b main
   git add .
   git commit -m "初始化个人定制版每日精简情报项目"
   git remote add origin https://github.com/<你的用户名>/ai-daily-brief.git
   git push -u origin main
   ```
   > 若命令行提示输入密码，请到 `GitHub -> Settings -> Developer settings -> Personal access tokens (Tokens classic)` 生成勾选了 `repo` 与 `workflow` 权限的 Token，在密码处粘贴该 `ghp_...` Token。
3. 打开仓库的 **Settings → Secrets and variables → Actions → Repository secrets**，点击 **`New repository secret`** **分别单独新建**以下 6 条记录（注意：每条必须独立创建，不要把全部内容放进一个 Secret）：

| Name | Secret 值 | 说明 |
| :--- | :--- | :--- |
| `LLM_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容接口地址 |
| `LLM_API_KEY` | `sk-...` | 大模型 API Key |
| `LLM_MODEL` | `deepseek-flash` | 模型名称 |
| `LLM_MAX_TOKENS` | `8192` | 最大输出 Token |
| `LLM_THINKING_MODE` | `low` | 可选：`low` / `disabled` / 留空 |
| `PUSHPLUS_TOKEN` | `你的PushPlusToken` | 个人微信推送 Token |

> 可选隐私增强：如需在公开仓库下隐藏个人背景文本，可额外添加 Secret `PROFILE_PROMPT_CONTENT` 粘贴你的提示词全文，程序会优先读取该环境变量覆盖 `config/profile_prompt.md`。

4. 进入仓库 **Actions → AI 每日精简情报定时推送 → Run workflow** 手动触发一次，确认绿勾且微信收到推送。

---

### 第 5 步：配置 `cron-job.org` 实现每天北京时间 08:30 准点触发

> **为什么不用 GitHub Actions 自带的 `on: schedule`？**
> GitHub 免费新账号的 `on: schedule` 经常会受到后端反滥用限制或队列拥堵影响导致静默 0 次触发；但手动触发接口 `workflow_dispatch` 始终稳定可用。因此使用免费的 `cron-job.org` 每天准点发送一条 HTTP POST 请求调用 `workflow_dispatch` 接口，**零服务器、电脑关机也 100% 准点执行，且仓库可保持 Private 私有**。

1. 在 GitHub 生成一个用于触发的 Personal Access Token（勾选 `repo` + `workflow`，有效期可选 `No expiration`）。
2. 注册并登录 [cron-job.org 控制台](https://console.cron-job.org)，进入 **Cronjobs → `+ CREATE CRONJOB`**：
   - **`COMMON` 页签**：
     - **Title**：`AI 每日精简情报`
     - **URL**：
       ```text
       https://api.github.com/repos/<你的用户名>/ai-daily-brief/actions/workflows/daily_brief.yml/dispatches
       ```
     - **Execution schedule**：选择 **`Every day`**，时间设为 **`08:30`**，时区确认设为 **`Asia/Shanghai`**。
   - **`ADVANCED` 页签**：
     - **Request method**：改为 **`POST`**
     - **Headers**（新增以下 5 条）：
       - `Authorization`: `Bearer <你的GitHub_PAT>`
       - `Accept`: `application/vnd.github+json`
       - `X-GitHub-Api-Version`: `2022-11-28`
       - `Content-Type`: `application/json`
       - `User-Agent`: `cron-job-org`
     - **Request body**：
       ```json
       {"ref":"main"}
       ```
3. 点击底部 **`TEST RUN`**，看到返回 **`204 No Content`** 且 GitHub Actions 立刻出现一条新运行记录后，点击 **`CREATE`** 保存即可。

---

## 四、日常微调与扩展

- **调整筛选偏好、黑名单或文风**：直接修改 [config/profile_prompt.md](config/profile_prompt.md) 并 `git push`，次日自动生效，无需改动任何 Python 代码。
- **更换通知渠道**：在 [src/ai_daily_brief/notifier.py](src/ai_daily_brief/notifier.py) 中继承 `BaseNotifier` 实现新渠道（如 WxPusher、企业微信群机器人、飞书机器人），并在 `create_notifier` 注册即可。

---

## 五、实战避坑记录

1. **`aihot.news` 返回 `406 compression_required`**：官方接口强制要求压缩传输，请求头必须携带 `Accept-Encoding: gzip`。
2. **带思考模式的模型输出空正文或中途截断**：如 `deepseek-flash` 默认开启 `high` 强度思考，会消耗大量 `max_tokens`。建议配置 `LLM_THINKING_MODE=low` 且 `LLM_MAX_TOKENS=8192`，代码层已加入空正文报错与长度截断告警。
3. **同一事件被不同媒体换词重复报道**：已在 `fetcher.py` 增加字符 2-gram 模糊标题相似度合并，并在 `profile_prompt.md` 加入板块内与跨板块强去重规则。
4. **GitHub Secrets 编辑页显示空白**：GitHub 保存 Secret 后永不明文回显，编辑时输入框为空属正常安全机制；每个环境变量必须单独创建独立 Secret。
