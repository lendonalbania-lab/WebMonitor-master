# 用 GitHub Actions 运行 WebMonitor（网址 / RSS 监控）

WebMonitor 原生形态是常驻的 Django + APScheduler 服务。GitHub Actions 是定时触发的无状态环境，
因此这里保留 WebMonitor 的核心（抓取 → 解析 → 规则/增量判断 → 通知），把调度交给 Actions 的
`schedule`，把「上一次的内容」存成 `.monitor_state/<id>.json` 并在变化时提交回仓库，实现零服务器、
零成本的增量监控。

## 在 GitHub 上添加网址 / RSS（无需改代码）

有三种方式，任选其一：

### 方式一：在 Actions 页面点按钮添加（最省事）

1. 打开仓库的 **Actions** 页面，左侧选择 **WebMonitor: 网址与 RSS 监控**；
2. 点右侧 **Run workflow** 下拉；
3. 填写：
   - `add_url`：要监控的网址或 RSS 地址，例如 `https://example.com/feed.xml`
   - `add_type`：`rss`（RSS/Atom 订阅）、`links`（监控新出现的链接，适合新闻/公告列表）、`page`（监控页面正文变化）、`auto`（自动判断）
   - `add_name`：显示名称（可留空）
4. 点 **Run workflow**。工作流会把这条订阅写进 `monitor/subscriptions.yml` 并提交，随后立即执行一次检查。

> 只做检查、不添加时，把 `add_url` 留空直接运行即可。

### 方式二：直接编辑 `monitor/subscriptions.yml`

在 GitHub 网页打开 `monitor/subscriptions.yml`，点铅笔图标编辑，按格式加一行即可（不用写选择器）：

```yaml
subscriptions:
  - name: 某某博客
    url: https://example.com/feed.xml
    type: rss
  - name: 某新闻列表页
    url: https://example.com/news
    type: links
  - name: 某个会变化的页面
    url: https://example.com/index.html
    type: page
```

提交后下一次定时任务（每 20 分钟）会自动发现并执行。

### 方式三：新增独立的 `monitor/*.yml`（高级，需写选择器）

适合需要精确控制选择器/规则/下钻的场景。复制 `monitor/` 下任一现有配置，改 `id` / `name` / `url` 与
`item_selector` / `fields`。工作流会自动遍历 `monitor/*.yml`。

## `type` 说明

| type | 含义 | 适用场景 |
| --- | --- | --- |
| `rss` | 解析 RSS/Atom，按条目 id 增量比对 | 有 RSS 输出的博客、公众号镜像、RSSHub 路由等 |
| `links` | 抓取页面所有链接，出现新链接时通知 | 新闻/公告/文章列表页 |
| `page` | 提取页面正文片段，内容变化时通知并给出差异 | 价格页、状态页、单篇文章等 |
| `auto` | 是 RSS 就按 `rss`，否则按 `page` | 不确定地址类型时 |

进阶参数可写在单条订阅下：`selector` / `selector_type`（只监控某区域）、`ignore`（正则去噪）、
`link_re`（links 模式只保留匹配链接）、`same_domain`、`notify_on_first_run` 等。

## 已接入的监控任务

| 配置文件 | 名称 | 数据源 | 说明 |
| --- | --- | --- | --- |
| `monitor/subscriptions.yml` | 订阅清单 | 由你添加 | 在 GitHub 上添加网址/RSS 的主入口 |
| `monitor/szhgh_tianjin.yml` | 红歌会网“天津”搜索结果 | `https://www.szhgh.com/e/search/result/?searchid=5269` | 搜索结果第 1 页按发布时间倒序，新增条目即新文章 |
| `monitor/szhgh_haiguisheng.yml` | 红歌会网“郝贵生”搜索结果 | `https://www.szhgh.com/e/search/result/?searchid=352` | 同上，模板与选择器一致 |
| `monitor/mzfxw_haiguisheng.yml` | 民族复兴网“郝贵生”搜索 | `https://m.mzfxw.com/search` | **POST 表单**搜索（自动获取 `_token`），解析 `li.item-article` |

> 工作流遍历 `monitor/*.yml` 逐个执行，互不影响；某个任务失败不会阻止其它任务，但本次工作流最终会标记失败。

## 新增/修改的文件

| 文件 | 作用 |
| --- | --- |
| `monitor/subscriptions.yml` | 订阅清单：只需 `name` / `url` / `type`，在 GitHub 上直接加网址/RSS |
| `scripts/add_subscription.py` | 向订阅清单追加一条（供 Actions 手动触发使用） |
| `scripts/action_monitor.py` | 单次检查运行器：支持 list / single / rss / page / links / auto，复用规则引擎 |
| `.github/workflows/monitor.yml` | 工作流：每 20 分钟巡检，支持手动触发与在线添加订阅 |
| `requirements-action.txt` | 运行器轻量依赖（requests / parsel / PyYAML / feedparser） |
| `requirements-test.txt` | `Tests` 工作流的最小测试依赖（Python 3.12 可用） |
| `.monitor_state/*.json` | 状态文件：已见过的条目/内容，用于增量比对 |

## 监控逻辑

### 网页列表模式（`mode: list`，需选择器）

1. 抓取列表页；用 `item_selector` 取出每条结果，再按 `fields` 提取字段。
2. 以 `key`（默认 `url`）为唯一标识，与状态文件比对，得到新增条目。
3. 有新增时发送通知并写回状态；无变化不产生提交。
4. 解析条目数低于 `require` 时视为页面异常/反爬，报错且不更新状态。

### POST 表单站点（`mode: list` + `method: POST`）

有些站点搜索不是 GET 链接，而是 POST 表单，且带一次性 CSRF 令牌（如 Laravel 的 `_token`）。
运行器支持先 GET 取令牌、再带表单 POST，令牌每次运行自动刷新，无需手写：

```yaml
url: https://m.mzfxw.com/search
method: POST
headers:
  User-Agent: "Mozilla/5.0 (Linux; Android 12; Pixel 5) ... Mobile Safari/537.36"
  Referer: https://m.mzfxw.com/search
  Origin: https://m.mzfxw.com
token:                                  # 先 GET 该页，按选择器取出令牌
  url: https://m.mzfxw.com/search
  selector: "//input[@name='_token']/@value"
  field: _token
form:                                   # 表单字段
  keywords: 郝贵生
mode: list
selector_type: xpath
item_selector: "//li[contains(@class,'item-article')]"
key: url
fields:
  title: ".//h3//text()"
  url: ".//h3/a/@href"
  author: ".//span[contains(@class,'author')]/text()"
  date: ".//span[contains(@class,'date')]/text()"
```

> 原理：每次运行新建会话 → GET `token.url` 获取最新令牌与 Cookie → 带 `form` + 令牌 POST 到 `url`。
> 若某站不需要令牌，删掉 `token:` 段即可；若令牌在 `<meta>` 里，把 `selector` 换成对应 xpath/css 即可。

### 新链接模式（`mode: links`，无需选择器）

1. 抓取页面所有 `<a href>`，自动补全为绝对地址。
2. 默认只保留同域名链接，可用 `link_re` 进一步过滤，用 `min_title_chars` 过滤过短文字。
3. 出现此前没见过的链接即通知（输出链接文字 + 地址）。

### 页面变化模式（`mode: page`，无需选择器）

1. 去掉脚本/样式/导航等噪声后提取正文文本片段。
2. 片段集合与上次不同即通知，并给出简洁 diff（`+` 新增 / `-` 消失）。
3. 可用 `selector/css|xpath` 限定区域，用 `ignore` 正则去掉时间戳等易变内容。

### RSS 模式（`mode: rss`）

1. 请求 RSS 地址（如设置了仓库变量 `RSSHUB_BASE` 会自动替换 rsshub.app 域名）。
2. feedparser 解析，按条目 `id`（guid）增量比对。
3. 若 RSSHub 返回 403（公共实例的 Cloudflare 校验在数据中心 IP 上很常见）或解析为空，
   若配置了 `fallback` 会尝试回退数据源（内置 `bilibili_space`：B 站「用户动态」接口，仅作能力保留）。
4. 回退源同样以 `id` 为唯一标识，RSS 与回退源之间切换不会重复推送。

### 单值模式（`mode: single`，可选）

与 WebMonitor 后台任务一致：`selector` 提取内容 → `rule` 规则引擎判断 → 变化才通知：

```yaml
mode: single
selector_type: xpath
selector: //div[@id="price"]/text()
template: "当前价格：{content}"
rule: "-more 100"   # 支持 -contain / -without / -increase / -decrease / -equal / -less / -more
```

### 下钻到详情页（`detail`，可选）

发现新增条目后，可继续访问每条新条目的详情页提取更深一层字段，并写进通知：

```yaml
detail:
  enabled: true
  max_items: 5
  timeout: 15
  retries: 1
  max_chars: 300
  fields:
    published_at:
      xpath: "//div[contains(@class,'info_text') and contains(@class,'line1')]/text()[1]"
      re: '(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})'
    author:
      xpath: "//div[contains(@class,'info_text') and contains(@class,'line1')]/text()[last()]"
      re: "作者：(.*)"
    source: "//div[contains(@class,'info_text') and contains(@class,'line1')]/a[1]/text()"
    content:
      xpath: "//article[@id='content']//text()"
      re: '([\s\S]+)'
  template: "{published_at} ｜ 作者：{author} ｜ 来源：{source}\n正文节选：{content}"
```

- 下钻只作用于「本次新增」的条目，只修改通知副本，不会把详情写进状态文件；单条失败只记日志。
- 两个搜索任务的配置已启用该下钻；订阅清单里的任务默认不启用。

## 聚合页面（监控面板）

除了 Webhook / Issue，每次运行后还会自动生成一个静态面板 `docs/status/index.html`，包含：

- **监控任务**：每个任务的最新状态、条数与最新条目；
- **人物归档**：把与某人物相关的多个来源（如民族复兴网、红歌会网）的文章合并，**按时间倒序**归档，
  并区分 **「本人文章 / 他人相关」**（依据文章详情页的作者字段 + 标题规则判定，可筛选）；
- 搜索框与按来源筛选；页面每 5 分钟自动刷新。

归档会写到 `.monitor_state/archive_<key>.json` 并随工作流提交，因此即使文章从列表页翻页消失，归档仍会保留并持续累积。
目前内置「郝贵生文章归档」：自动汇总任务名/ID 含「郝贵生 / haiguisheng」的所有任务（民族复兴网、红歌会网）。
要增加其他人物，在 `scripts/build_dashboard.py` 的 `ARCHIVE_GROUPS` 里加一组 `key/title/keywords` 即可。

### 打开方式（GitHub Pages）

1. 仓库 **Settings → Pages** → Source 选 **Deploy from a branch**；
2. Branch 选 `main`，目录选 **/docs**，保存；
3. 访问 `https://<你的用户名>.github.io/<仓库名>/status/`。

> 面板由 `.monitor_state/*.json` 与 `.monitor_state/history.jsonl` 生成，工作流每次运行后自动重建并提交。
> 若已有 docsify 文档站，侧边栏也加入了「监控面板」入口。

### 本地预览

```bash
python scripts/build_dashboard.py
python -m http.server -d docs 8000
# 打开 http://localhost:8000/status/
```

## 通知通道（Webhook 第一时间推送）

默认会把新内容写成 **GitHub Issue**（用内置 `GITHUB_TOKEN`，无需配置）。
要让变化「第一时间」推到你自己的渠道，配置一个 **Webhook** 即可：检测到新内容的同一次运行内立即 POST 出去。

### 1) 设置（30 秒）

仓库 **Settings → Secrets and variables → Actions**：

- **Secrets** 新增 `WEBHOOK_URL` = 你的机器人 / 服务地址（必填）
- **Variables**（可选）`WEBHOOK_TYPE` = 指定类型；**不填则按域名自动识别**
- **Variables**（可选）`DISABLE_GITHUB_ISSUE` = `true`，则不再创建 Issue，只发 Webhook

设置后点一次 **Run workflow**（或等下一次定时）即可生效。

### 2) 支持的类型（自动识别）

| `WEBHOOK_TYPE` | 地址特征 | 说明 |
| --- | --- | --- |
| `generic` | 其它 | 自定义 JSON：`{"title","content","items"}`，对接你自己的服务 |
| `wecom` | `qyapi.weixin.qq.com` | 企业微信群机器人（markdown） |
| `feishu` | `open.feishu.cn` | 飞书自定义机器人（交互卡片） |
| `dingtalk` | `oapi.dingtalk.com` | 钉钉（也可用 `DINGTALK_WEBHOOK`/`DINGTALK_SECRET`） |
| `slack` | `hooks.slack.com` | Slack Incoming Webhook |
| `discord` | `discord.com/api/webhooks` | Discord Webhook |
| `serverchan` | `sctapi.ftqq.com` | Server酱（SendKey） |
| `pushplus` | `pushplus` | PushPlus 推送加 |
| `bark` | `api.day.app` | Bark（iOS） |

常见获取方式：

- **企业微信**：群 → 群机器人 → 添加 → 复制 Webhook 地址 → 存为 `WEBHOOK_URL`
- **飞书**：群 → 设置 → 群机器人 → 自定义机器人 → 复制 Webhook
- **Bark**：`https://api.day.app/你的Key` → 存为 `WEBHOOK_URL`（标题/正文自动带上）
- **Server酱**：`https://sctapi.ftqq.com/你的SendKey.send`
- **自建服务**：接收 `{"title","content","items"}` 的任意 HTTP 端点

### 3) 自建服务接收示例（generic）

推送体示例：

```json
{
  "title": "【某博客】新增 1 条",
  "content": "1. 文章标题\n   2026-12-27\n   https://example.com/a.html",
  "items": [{"title": "文章标题", "url": "https://example.com/a.html", "date": "2026-12-27"}]
}
```

服务返回 HTTP 2xx 即视为成功；失败会记警告（不影响其它通道）。

### 4) 关于「第一时间」的真实延迟

- GitHub 的 `schedule` 是**尽力而为**：最小间隔 5 分钟，且低活跃仓库常被延后，**可能十几分钟到几十分钟**。
- 本仓库已把 cron 调到 GitHub 允许的最快档 `*/5 * * * *`。
- 想更接近实时，可用**外部定时器**每 5 分钟调用一次 `workflow_dispatch`（工作流已支持），例如：

```bash
curl -X POST \
  -H "Authorization: Bearer <你的PAT>" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/<owner>/<repo>/actions/workflows/monitor.yml/dispatches \
  -d '{"ref":"main"}'
```

PAT 需要 `Actions: write` 权限；cron-job.org 或一台常开服务器的 crontab 都可以。

### 5) 其它通道

`DINGTALK_WEBHOOK` / `DINGTALK_SECRET`、GitHub Issue 等仍可同时使用；多个通道互不影响。
若所有通道都失败，脚本报错退出且不写状态，下一次运行会重试推送。

| Secret / Variable | 说明 |
| --- | --- |
| `WEBHOOK_URL` | Webhook 地址（企业微信/飞书/钉钉/Slack/Discord/Server酱/PushPlus/Bark/自定义） |
| `WEBHOOK_TYPE`（Variable） | 强制指定 Webhook 类型；留空自动识别 |
| `DISABLE_GITHUB_ISSUE`（Variable） | 设为 `true` 时不创建 Issue |
| `DINGTALK_WEBHOOK` | 钉钉机器人 Webhook 地址，发送 Markdown 消息 |
| `DINGTALK_SECRET` | 钉钉机器人“加签”密钥（开启了加签才需要） |
| `RSSHUB_BASE`（Variable） | 自建 RSSHub 地址，如 `https://rsshub.example.com`，用于替换 rsshub.app |

## AI 解读变化（可选）

检测到变化时，可让大模型对「变化了什么、关键点是什么、可能意味着什么」生成一段中文解读，一并写进通知
（Webhook / Issue）。使用任意 **OpenAI 兼容**接口（DeepSeek、OpenAI、Moonshot 等均可）。

### 1) 配置

**Settings → Secrets and variables → Actions**：

| 名称 | 类型 | 说明 |
| --- | --- | --- |
| `AI_API_KEY` | Secret | 大模型 API Key（必填才启用） |
| `AI_BASE_URL` | Variable | 接口地址，默认 `https://api.openai.com/v1`；DeepSeek 用 `https://api.deepseek.com/v1` |
| `AI_MODEL` | Variable | 模型名，默认 `gpt-4o-mini`；DeepSeek 用 `deepseek-chat` |
| `AI_ANALYZE` | Variable | 设为 `true` 时对所有任务启用；否则只在配置了 `ai: true` 的任务启用 |

### 2) 按任务启用（可选，控制成本）

在 `monitor/subscriptions.yml` 的某条订阅下加：

```yaml
  - name: 某新闻列表
    url: https://example.com/news
    type: links
    ai: true
```

也可以写成对象，自定义提示词/长度/模型：

```yaml
    ai:
      enabled: true
      model: deepseek-chat
      max_chars: 4000
      prompt: "你是时政分析助手，请用中文概括新增内容并指出重点。"
```

### 3) 行为说明

- 只在**有变化且准备通知**时调用 AI，无变化不产生费用；
- AI 调用失败只记警告，**不影响原有通知**（不会被 AI 卡住）；
- 解读会以 `—— AI 解读 ——` 段落附在通知正文末尾；
- `page` 模式会把变化前后内容与 diff 一起交给模型；`rss/links/list` 模式会把新增条目交给模型概括。

## 启用步骤

1. 把本仓库推送到 GitHub（包含 `.github/workflows/`、`monitor/`、`scripts/`、`requirements-action.txt`、`.monitor_state/`）。
2. 仓库 **Settings → Actions → General → Workflow permissions**，选择“Read and write permissions”
   （工作流已声明 `contents: write`、`issues: write`）。
3. 在 **Actions** 页面启用 **WebMonitor: 网址与 RSS 监控**，可先点 **Run workflow** 手动跑一次确认。
4. 之后每 20 分钟自动运行；有新内容时生成 Issue，并更新 `.monitor_state/` 与 `monitor/subscriptions.yml`。

## 本地调试

```bash
python -m venv .venv && .venv/Scripts/activate      # Linux/macOS: source .venv/bin/activate
pip install -r requirements-action.txt

# 检查全部配置（含订阅清单）
python scripts/action_monitor.py --config monitor --dry-run
# 单个任务
python scripts/action_monitor.py --config monitor/subscriptions.yml --dry-run
# 添加订阅（本地）
python scripts/add_subscription.py --url https://example.com/feed.xml --type rss --name 示例
```

本地无 `GITHUB_TOKEN` / webhook 时，通知内容直接打印到日志。

## 注意事项

- GitHub 的 `schedule` 最小间隔 5 分钟，实际可能延迟数分钟；仓库 60 天无任何提交时定时任务会被自动禁用。
- 状态提交信息带 `[skip ci]`，`Tests` 工作流已忽略 `.monitor_state/**`。
- `rsshub.app` 公共实例带 Cloudflare 校验，GitHub Actions 服务器 IP 大概率会收到 403；若要用 RSSHub，
  建议配置 `RSSHUB_BASE` 指向自建实例。
- 单个易失效的数据源可在其配置里加 `optional: true`：抓取失败只记警告、**不会让整条工作流失败**。
- `page` 模式对含大量广告/时间戳的页面可能偏敏感，建议配合 `selector` 缩小区域或 `ignore` 去噪；
  `links` 模式通常更适合新闻列表页。
