#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
根据监控状态与历史，生成静态聚合页面（默认 docs/status/index.html）。

用法：
    python scripts/build_dashboard.py
    python scripts/build_dashboard.py --output docs/status/index.html

数据来源：
    .monitor_state/*.json     每个监控任务的最新状态
    .monitor_state/history.jsonl  每次检测到变化的记录（由 action_monitor.py 写入）

生成的页面为单文件（内联 CSS/JS），可直接用 GitHub Pages 发布。
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))


def load_tasks(state_dir: Path):
    tasks = []
    for path in sorted(state_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or not data.get("id"):
            continue
        records = data.get("records") or {}
        seen = data.get("seen") or []
        latest = []
        if isinstance(records, dict):
            # 按 seen 顺序取最近 6 条（seen 是出现顺序，末尾为最新）
            keys = [k for k in seen if k in records][-6:]
            if not keys:
                keys = list(records.keys())[-6:]
            for k in reversed(keys):
                r = records.get(k) or {}
                latest.append(
                    {
                        "title": r.get("title", ""),
                        "url": r.get("url", ""),
                        "date": r.get("date", "") or r.get("published", ""),
                    }
                )
        elif data.get("last_content"):
            snippet = str(data.get("last_content"))[:200].replace("\n", " ")
            latest.append({"title": snippet, "url": data.get("url", ""), "date": data.get("last_run", "")})
        tasks.append(
            {
                "id": data.get("id"),
                "name": data.get("name") or data.get("id"),
                "mode": data.get("mode", ""),
                "url": data.get("url", ""),
                "last_run": data.get("last_run", ""),
                "last_count": data.get("last_count", len(seen) or len(records)),
                "latest": latest,
            }
        )
    return tasks


def load_history(history_file: Path, limit=500):
    events = []
    if history_file.exists():
        for line in history_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except Exception:
                continue
    events.sort(key=lambda e: e.get("ts", ""), reverse=True)
    return events[:limit]


def rel_time(ts):
    """把 ISO 时间转成 'x 分钟前'，解析失败则原样返回。"""
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CST)
        delta = datetime.now(CST) - dt
        sec = int(delta.total_seconds())
        if sec < 60:
            return "刚刚"
        if sec < 3600:
            return "{} 分钟前".format(sec // 60)
        if sec < 86400:
            return "{} 小时前".format(sec // 3600)
        return "{} 天前".format(sec // 86400)
    except Exception:
        return ts


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>WebMonitor 监控面板</title>
<style>
  :root{
    --bg:#0f1115; --panel:#171a21; --panel2:#1e222b; --text:#e6e8ee; --muted:#8b93a7;
    --accent:#4f8cff; --ok:#3ddc97; --warn:#ffb454; --line:#2a2f3a;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue","PingFang SC","Microsoft YaHei",sans-serif}
  a{color:var(--accent);text-decoration:none}
  a:hover{text-decoration:underline}
  header{padding:22px 20px 10px;max-width:1200px;margin:0 auto}
  h1{margin:0;font-size:22px;letter-spacing:.5px}
  .sub{color:var(--muted);font-size:13px;margin-top:6px}
  .wrap{max-width:1200px;margin:0 auto;padding:10px 20px 60px}
  .stats{display:flex;gap:14px;flex-wrap:wrap;margin:16px 0 20px}
  .stat{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 18px;min-width:130px}
  .stat b{display:block;font-size:22px}
  .stat span{color:var(--muted);font-size:12px}
  .controls{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:18px}
  input[type=search]{flex:1;min-width:220px;background:var(--panel);border:1px solid var(--line);color:var(--text);padding:9px 12px;border-radius:10px;outline:none}
  input[type=search]:focus{border-color:var(--accent)}
  .chip{background:var(--panel);border:1px solid var(--line);color:var(--muted);padding:6px 11px;border-radius:999px;cursor:pointer;font-size:12px}
  .chip.active{background:rgba(79,140,255,.16);border-color:var(--accent);color:#cfe0ff}
  h2{font-size:15px;color:var(--muted);font-weight:600;margin:26px 0 12px;letter-spacing:.5px;text-transform:uppercase}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
  .card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px;display:flex;flex-direction:column;gap:8px}
  .card .top{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}
  .card .name{font-weight:600;font-size:15px}
  .badge{font-size:11px;padding:2px 8px;border-radius:999px;background:var(--panel2);color:var(--muted);border:1px solid var(--line);white-space:nowrap}
  .badge.mode{color:#a9c4ff}
  .meta{color:var(--muted);font-size:12px;display:flex;gap:10px;flex-wrap:wrap}
  .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-right:5px;vertical-align:middle}
  .items{list-style:none;margin:4px 0 0;padding:0;border-top:1px dashed var(--line)}
  .items li{padding:6px 0;border-bottom:1px dashed var(--line);font-size:13px}
  .items li:last-child{border-bottom:0}
  .items .d{color:var(--muted);font-size:11px;margin-left:6px}
  .empty{color:var(--muted);font-size:13px;padding:10px 0}
  .timeline{display:flex;flex-direction:column;gap:10px}
  .event{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:12px;padding:12px 14px}
  .event .head{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:4px}
  .event .t{color:var(--muted);font-size:12px}
  .event .title{font-weight:600}
  .event .summary{color:#b9c0d0;font-size:13px;margin-top:3px;white-space:pre-wrap}
  details{margin-top:6px}
  details summary{cursor:pointer;color:var(--warn);font-size:12px}
  details .ai{white-space:pre-wrap;color:#d9dee9;font-size:13px;margin-top:6px;background:var(--panel2);border-radius:8px;padding:10px}
  footer{color:var(--muted);font-size:12px;text-align:center;padding:20px}
  @media(prefers-color-scheme:light){
    :root{--bg:#f5f7fb;--panel:#fff;--panel2:#f0f3f9;--text:#1a1f2b;--muted:#667085;--line:#e3e8f0;--accent:#2563eb;--warn:#b45309}
  }
</style>
</head>
<body>
<header>
  <h1>WebMonitor 监控面板</h1>
  <div class="sub">聚合所有监控任务的最新状态与变化记录 · 每 5 分钟自动刷新 · 生成于 <span id="generated"></span></div>
</header>
<div class="wrap">
  <div class="stats" id="stats"></div>
  <div class="controls">
    <input type="search" id="q" placeholder="搜索标题 / 来源 / 关键词…">
    <div id="chips" style="display:flex;gap:8px;flex-wrap:wrap"></div>
  </div>

  <h2>监控任务</h2>
  <div class="grid" id="tasks"></div>

  <h2>变化时间线</h2>
  <div class="timeline" id="timeline"></div>
</div>
<footer>由 WebMonitor GitHub Action 自动生成 · 数据来自 .monitor_state</footer>

<script>
const DATA = __DATA__;
const state = { task: "all", q: "" };

function esc(s){
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function rel(ts){ return ts || ""; }
function fmtTime(ts){ return esc(ts ? ts.replace("T"," ").slice(0,16) : ""); }

function renderStats(){
  const total = DATA.tasks.length;
  const events = DATA.events.length;
  const lastRun = DATA.tasks.map(t=>t.last_run).filter(Boolean).sort().pop() || "";
  document.getElementById("generated").textContent = DATA.generated;
  document.getElementById("stats").innerHTML = [
    ["监控任务", total],
    ["变化记录", events],
    ["最近运行", fmtTime(lastRun)],
  ].map(([k,v])=>`<div class="stat"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join("");
}

function renderChips(){
  const names = [...new Map(DATA.tasks.map(t=>[t.id,t.name])).entries()];
  const el = document.getElementById("chips");
  el.innerHTML = [`<span class="chip active" data-id="all">全部</span>`]
    .concat(names.map(([id,name])=>`<span class="chip" data-id="${esc(id)}">${esc(name)}</span>`)).join("");
  el.querySelectorAll(".chip").forEach(c=>c.onclick=()=>{
    state.task = c.dataset.id;
    el.querySelectorAll(".chip").forEach(x=>x.classList.toggle("active", x===c));
    renderTimeline();
  });
}

function match(text){
  if(state.task!=="all" && text.task_id!==state.task) return false;
  if(!state.q) return true;
  const q = state.q.toLowerCase();
  return [text.title,text.summary,text.task_name,text.url].join(" ").toLowerCase().includes(q);
}

function renderTasks(){
  const el = document.getElementById("tasks");
  if(!DATA.tasks.length){ el.innerHTML = `<div class="empty">暂无任务</div>`; return; }
  el.innerHTML = DATA.tasks.map(t=>{
    const items = (t.latest||[]).map(i=>`<li><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title||i.url)}</a><span class="d">${esc(i.date)}</span></li>`).join("");
    return `<div class="card">
      <div class="top"><div class="name">${esc(t.name)}</div><span class="badge mode">${esc(t.mode||"")}</span></div>
      <div class="meta"><span><span class="dot"></span>${esc(t.last_count)} 条</span><span>运行：${fmtTime(t.last_run)}</span></div>
      <div class="meta"><a href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.url)}</a></div>
      ${items?`<ul class="items">${items}</ul>`:`<div class="empty">暂无条目</div>`}
    </div>`;
  }).join("");
}

function renderTimeline(){
  const el = document.getElementById("timeline");
  const list = DATA.events.filter(match);
  if(!list.length){ el.innerHTML = `<div class="empty">暂无变化记录${DATA.events.length?"（当前筛选无结果）":"（等待首次变化）"}</div>`; return; }
  el.innerHTML = list.map(e=>{
    const ai = e.ai ? `<details><summary>AI 解读</summary><div class="ai">${esc(e.ai)}</div></details>` : "";
    const sum = e.summary ? `<div class="summary">${esc(e.summary)}</div>` : "";
    return `<div class="event">
      <div class="head">
        <span class="badge">${esc(e.task_name||e.task_id||"")}</span>
        <span class="title"><a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.title||e.url)}</a></span>
        <span class="t">${fmtTime(e.ts)}</span>
      </div>
      ${sum}${ai}
    </div>`;
  }).join("");
}

document.getElementById("q").addEventListener("input", e=>{ state.q = e.target.value.trim(); renderTimeline(); });
renderStats(); renderChips(); renderTasks(); renderTimeline();
</script>
</body>
</html>
"""


def build(state_dir: Path, history_file: Path, output: Path):
    tasks = load_tasks(state_dir)
    events = load_history(history_file)
    for e in events:
        e["_rel"] = rel_time(e.get("ts", ""))
    data = {
        "generated": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "tasks": tasks,
        "events": events,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA__", payload)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    return len(tasks), len(events), output


def main():
    parser = argparse.ArgumentParser(description="生成 WebMonitor 静态聚合页面")
    parser.add_argument("--state-dir", default=str(ROOT / ".monitor_state"), help="状态目录")
    parser.add_argument("--history", default=str(ROOT / ".monitor_state" / "history.jsonl"), help="历史文件")
    parser.add_argument("--output", default=str(ROOT / "docs" / "status" / "index.html"), help="输出 HTML")
    args = parser.parse_args()
    n_tasks, n_events, out = build(Path(args.state_dir), Path(args.history), Path(args.output))
    print("聚合页面已生成：{}（任务 {} 个，变化记录 {} 条）".format(out, n_tasks, n_events))


if __name__ == "__main__":
    main()
