# 本地运行 WebMonitor 与测试记录

原仓库的 `requirements.txt` 锁定 Django 2.2 / Scrapy 1.6 / selenium 3 等，只能装在 Python 3.6~3.9；
本机只有 Python 3.13，因此本地运行改用现代依赖栈（见 `requirements-local.txt`），并对源码做了三处最小适配。

## 一、已做的适配（保持向后兼容）

| 文件 | 改动 | 原因 |
| --- | --- | --- |
| `task/utils/selector/selector.py` | `Scrapy Selector` 导入失败时回退到同源 `parsel.Selector` | 本地不装 Scrapy/Twisted 也能用 xpath/css 解析，接口完全一致 |
| `task/views.py` | 调度器改为 `start_scheduler()`：只在 `runserver` 或 `WEBMONITOR_START_SCHEDULER=1` 时启动；启动后延迟 1 秒按数据库 `TaskStatus` 恢复活跃任务 | 新版 django-apscheduler 在 `add_job` 时立即写 `django_apscheduler_djangojob` 表，旧代码在 `migrate` 阶段就会因表不存在报错；同时避免循环导入，并保证重启后定时任务不丢 |
| `webmonitor/settings.py` | 新增 `LOGIN_REDIRECT_URL = '/'` | Django 5 登录后默认跳 `/accounts/profile/` 会 404，后台实际挂载在根路径 |

## 二、新增的本地文件

| 文件 | 说明 |
| --- | --- |
| `requirements-local.txt` | 本地依赖：Django 5.2.x、django-simpleui 2026.x、django-apscheduler 0.7、django-import-export 4.x、parsel、feedparser、requests 等 |
| `scripts/local_echo_server.py` | 纯标准库本地回声服务（127.0.0.1:8765）：`POST /hook` 接收自定义通知并落盘 `.workbuddy/local/notifications.jsonl`；`/page.html` 固定页面、`/tick.html` 每次变化的时钟页、`/bili.xml` 模拟 RSSHub 的 B 站动态 RSS |
| `scripts/local_seed.py` | 幂等初始化：通知方式「本地回显Webhook」+ 网页任务「红歌会网-天津搜索」(searchid=5269) +「红歌会网-郝贵生搜索」(searchid=352) + RSS 任务「B站-红歌会网动态(RSSHub)」，频率 30 分钟 |
| `scripts/local_start.sh` | 一键启动：migrate → initadmin → seed → 启动回声服务 → runserver |
| `.venv/` | 本地虚拟环境（已加入 `.gitignore`） |
| `db/db.sqlite3` | 已迁移的本地数据库（已在 `.gitignore`），管理员 `admin / admin123` |
| `.gitignore` | 追加 `.venv/`、`static/log/`、`.workbuddy/local/` |

## 三、启动方式

```bash
# 方式 1：已搭好，直接启动
bash scripts/local_start.sh

# 方式 2：手动分步（Git Bash）
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py initadmin --username admin --password admin123
.venv/Scripts/python.exe scripts/local_seed.py
.venv/Scripts/python.exe scripts/local_echo_server.py   # 终端 1
.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload   # 终端 2
```

- 后台地址：http://127.0.0.1:8000/ ，账号 `admin` / `admin123`
- 通知记录：`.workbuddy/local/notifications.jsonl`（每行一条 JSON）
- 运行日志：`static/log/log.txt`

## 四、测试内容与结果

### 1. 单个网页任务（原 `monitor()` 直接调用）

网页监控任务采用与 WebMonitor 后台一致的「多选择器 + 模板」写法，监控搜索结果第 1 条（`li[1]`，新文章会顶到第 1 条）：

```
title{//div[@class="result_list"]/ul/li[1]//h2/a//text()}
link{//div[@class="result_list"]/ul/li[1]//h2/a/@href}
date{//div[@class="result_list"]/ul/li[1]//span[@class="newstime"]/text()}
category{//div[@class="result_list"]/ul/li[1]//span[@class="aboutclass"]/a/text()}
```

| 步骤 | 结果 |
| --- | --- |
| 首次调用 `monitor(1, 'html')` | 偶发 `ReadTimeout`（站点响应超过代码内置的 10 秒超时），任务状态记录异常，未写内容 |
| 再次调用 | 抓取成功，内容与空值不同 → 判定变化并发送通知，内容落库 |
| 再次调用（无变化） | `成功执行但未监测到变化`，不发通知 |
| 把 Content 改成模拟旧值再调用 | 再次判定变化并发送通知（证明增量比对和通知链路有效） |

本地回声服务共收到 4 条通知：天津搜索变化 2 条、郝贵生搜索首次 1 条、本地 RSS 夹具首次 1 条。

### 2. 第二个网页任务

`monitor(2, 'html')` → `监测到变化，最新值为班门弄斧聊党性——郝贵生教授两篇文章读后感 …`，正常。

### 3. RSS 任务

- 真实 `https://rsshub.app/bilibili/user/dynamic/519972867`：`Exception('无内容')` —— 该公共实例被 Cloudflare 拦截返回 403（与 GitHub Action 侧结论一致，Action 里靠 B 站接口回退解决）。
- 临时 RSS 任务指向本地夹具 `http://127.0.0.1:8765/bili.xml`：首次 `监测到变化，最新值：1284180854840492034`，再次 `成功执行但未监测到变化`，验证了原版 RSS 监控与通知链路可用；测试后已删除临时任务。

### 4. 调度器与后台页面

- 启动 `runserver --noreload` 后日志出现 `调度器已启动`，1 秒后自动恢复 `task_1`、`task_2`、`task_rss1` 三个定时任务。
- 把任务 1 频率临时调为 0.05 分钟（3 秒）观察：日志按周期出现 `rule: , content: …, status_code: 0`，`TaskStatus.last_run` 正常刷新；验证后已恢复 30 分钟。
- 登录后台（`/login/`）返回 302 跳回 `/`，`/task/task/`、`/task/taskstatus/`、`/task/rsstask/`、`/setting/notification/` 均返回 200 并显示任务/通知数据，simpleui 主题正常渲染。

## 五、与原版 WebMonitor 的差异说明

- 原版 xpath 选择器每个字段只取第一个匹配节点（`res[0]`），所以列表页用 `li[1]` 监控首条；无法像 GitHub Action 版那样对 20 条全量做集合 diff、也没有详情页下钻。需要这些能力时用 `scripts/action_monitor.py`。
- 原版请求超时写死 10 秒且不支持自动重试，红歌会网偶尔慢响应时会记录一次 `ReadTimeout`，下个周期会自愈。
- 本机 `rsshub.app` 被 Cloudflare 拦截，原版 RSS 任务对该地址会持续报 `无内容`；本地验证 RSS 逻辑请用回声服务的 `/bili.xml` 夹具。
