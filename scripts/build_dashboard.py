#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
根据监控状态与历史，生成静态聚合页面（默认 docs/status/index.html）。

内容：
  1. 监控任务卡片（每个任务最新状态 + 最新条目）
  2. 人物归档：把指定人物相关的多个来源文章合并，按时间倒序归档（长期累积）

归档会写入 .monitor_state/archive_<key>.json，由工作流自动提交，从而即使文章从列表页
翻页消失，归档仍保留。

用法：
    python scripts/build_dashboard.py
"""
import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

# 归档分组：按任务名/ID 里包含的关键词归集到某个人物
ARCHIVE_GROUPS = [
    {
        "key": "haiguisheng",
        "title": "郝贵生文章归档",
        "keywords": ["郝贵生", "haiguisheng"],
    },
]


def _norm_url(url):
    return (url or "").strip().split("#")[0]


def _source_label(task_name, task_id=""):
    text = (task_name or "") + " " + (task_id or "")
    if "民族复兴网" in text or "mzfxw" in text:
        return "民族复兴网"
    if "红歌会" in text or "szhgh" in text:
        return "红歌会网"
    return task_name or task_id or "其他"


def load_tasks(state_dir: Path):
    tasks = []
    for path in sorted(state_dir.glob("*.json")):
        if path.name.startswith("archive_"):
            continue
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


def collect_group_items(tasks, group, state_dir: Path):
    """从匹配的任务中收集条目，与已有归档合并。"""
    matched_ids = set()
    items = []
    for t in tasks:
        text = (t["name"] or "") + " " + (t["id"] or "")
        if not any(k.lower() in text.lower() for k in group["keywords"]):
            continue
        matched_ids.add(t["id"])
    for path in sorted(state_dir.glob("*.json")):
        if path.name.startswith("archive_"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("id") not in matched_ids:
            continue
        source = _source_label(data.get("name"), data.get("id"))
        for rec in (data.get("records") or {}).values():
            if not isinstance(rec, dict) or not rec.get("url"):
                continue
            items.append(
                {
                    "title": rec.get("title", ""),
                    "url": rec.get("url", ""),
                    "date": (rec.get("date") or "")[:16],
                    "source": source,
                    "task_id": data.get("id"),
                    "summary": (rec.get("summary") or "")[:160],
                }
            )
    return items


def update_archive(state_dir: Path, group, fresh_items, history_events):
    """合并旧归档 + 当前状态 + 历史事件，写入 archive_<key>.json，返回按时间倒序的列表。"""
    archive_file = state_dir / "archive_{}.json".format(group["key"])
    existing = []
    if archive_file.exists():
        try:
            data = json.loads(archive_file.read_text(encoding="utf-8"))
            existing = data.get("items") or []
        except Exception:
            existing = []

    by_url = {}
    for it in existing + fresh_items:
        url = _norm_url(it.get("url"))
        if not url:
            continue
        if url not in by_url:
            by_url[url] = {
                "title": it.get("title", ""),
                "url": it.get("url", ""),
                "date": it.get("date", ""),
                "source": it.get("source", ""),
                "task_id": it.get("task_id", ""),
                "summary": it.get("summary", ""),
            }

    # 历史事件里同一 URL 的也并入（补充已从列表页消失的老文章）
    for e in history_events:
        url = _norm_url(e.get("url"))
        if not url or url in by_url:
            continue
        text = (e.get("task_name") or "") + " " + (e.get("task_id") or "")
        if not any(k.lower() in text.lower() for k in group["keywords"]):
            continue
        by_url[url] = {
            "title": e.get("title", ""),
            "url": e.get("url", ""),
            "date": (e.get("date") or "")[:16],
            "source": _source_label(e.get("task_name"), e.get("task_id")),
            "task_id": e.get("task_id", ""),
            "summary": (e.get("summary") or "")[:160],
        }

    items = list(by_url.values())
    items.sort(key=lambda x: (x.get("date") or "", x.get("title") or ""), reverse=True)
    archive_file.write_text(
        json.dumps(
            {
                "key": group["key"],
                "title": group["title"],
                "updated": datetime.now(CST).isoformat(timespec="seconds"),
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return items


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
  .archive{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:8px 18px 16px}
  .archive h3{margin:14px 0 6px;font-size:15px}
  .year{color:var(--muted);font-size:13px;font-weight:600;margin:16px 0 6px;border-bottom:1px solid var(--line);padding-bottom:4px}
  .entry{display:flex;gap:12px;padding:8px 0;border-bottom:1px dashed var(--line);align-items:baseline}
  .entry:last-child{border-bottom:0}
  .entry .date{color:var(--muted);font-family:ui-monospace,Consolas,monospace;font-size:12px;white-space:nowrap;min-width:88px}
  .entry .t{flex:1}
  .entry .src{font-size:11px;color:#a9c4ff;background:var(--panel2);border:1px solid var(--line);border-radius:999px;padding:1px 8px;white-space:nowrap}
  footer{color:var(--muted);font-size:12px;text-align:center;padding:20px}
  @media(prefers-color-scheme:light){
    :root{--bg:#f5f7fb;--panel:#fff;--panel2:#f0f3f9;--text:#1a1f2b;--muted:#667085;--line:#e3e8f0;--accent:#2563eb}
  }
</style>
</head>
<body>
<header>
  <h1>WebMonitor 监控面板</h1>
  <div class="sub">监控任务状态 + 人物文章归档 · 每 5 分钟自动刷新 · 生成于 <span id="generated"></span></div>
</header>
<div class="wrap">
  <div class="stats" id="stats"></div>
  <div class="controls">
    <input type="search" id="q" placeholder="搜索标题 / 来源 / 关键词…">
    <div id="chips" style="display:flex;gap:8px;flex-wrap:wrap"></div>
  </div>

  <h2>监控任务</h2>
  <div class="grid" id="tasks"></div>

  <h2>人物归档</h2>
  <div id="archives"></div>
</div>
<footer>由 WebMonitor GitHub Action 自动生成 · 数据来自 .monitor_state（含 archive_*.json）</footer>

<script>
const DATA = __DATA__;
const state = { source: "all", q: "" };

function esc(s){
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtTime(ts){ return esc(ts ? ts.replace("T"," ").slice(0,16) : ""); }

function renderStats(){
  const total = DATA.tasks.length;
  const archived = DATA.archives.reduce((n,a)=>n+a.items.length,0);
  const lastRun = DATA.tasks.map(t=>t.last_run).filter(Boolean).sort().pop() || "";
  document.getElementById("generated").textContent = DATA.generated;
  document.getElementById("stats").innerHTML = [
    ["监控任务", total],
    ["归档文章", archived],
    ["最近运行", fmtTime(lastRun)],
  ].map(([k,v])=>`<div class="stat"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join("");
}

function renderChips(){
  const sources = [];
  DATA.archives.forEach(a=>a.items.forEach(i=>{ if(i.source && sources.indexOf(i.source)<0) sources.push(i.source); }));
  const el = document.getElementById("chips");
  el.innerHTML = [`<span class="chip active" data-s="all">全部来源</span>`]
    .concat(sources.map(s=>`<span class="chip" data-s="${esc(s)}">${esc(s)}</span>`)).join("");
  el.querySelectorAll(".chip").forEach(c=>c.onclick=()=>{
    state.source = c.dataset.s;
    el.querySelectorAll(".chip").forEach(x=>x.classList.toggle("active", x===c));
    renderArchives();
  });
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

function matchItem(i){
  if(state.source!=="all" && i.source!==state.source) return false;
  if(!state.q) return true;
  const q = state.q.toLowerCase();
  return [i.title,i.summary,i.source,i.url].join(" ").toLowerCase().includes(q);
}

function renderArchives(){
  const el = document.getElementById("archives");
  if(!DATA.archives.length){ el.innerHTML = `<div class="empty">暂无归档</div>`; return; }
  el.innerHTML = DATA.archives.map(a=>{
    const items = a.items.filter(matchItem);
    let inner = "";
    let lastYear = null;
    items.forEach(i=>{
      const y = (i.date||"").slice(0,4) || "未知";
      if(y!==lastYear){ inner += `<div class="year">${esc(y)}</div>`; lastYear = y; }
      inner += `<div class="entry">
        <span class="date">${esc(i.date||"")}</span>
        <span class="t"><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title||i.url)}</a></span>
        <span class="src">${esc(i.source||"")}</span>
      </div>`;
    });
    if(!items.length) inner = `<div class="empty">没有匹配的文章</div>`;
    return `<div class="archive"><h3>${esc(a.title)} <span class="badge">${esc(items.length)} 篇</span></h3>${inner}</div>`;
  }).join("");
}

document.getElementById("q").addEventListener("input", e=>{ state.q = e.target.value.trim(); renderArchives(); });
renderStats(); renderChips(); renderTasks(); renderArchives();
</script>
</body>
</html>
"""


def build(state_dir: Path, history_file: Path, output: Path):
    tasks = load_tasks(state_dir)
    events = load_history(history_file)
    archives = []
    for group in ARCHIVE_GROUPS:
        fresh = collect_group_items(tasks, group, state_dir)
        items = update_archive(state_dir, group, fresh, events)
        archives.append({"key": group["key"], "title": group["title"], "items": items})

    data = {
        "generated": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "tasks": tasks,
        "archives": archives,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA__", payload)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    n_archived = sum(len(a["items"]) for a in archives)
    return len(tasks), n_archived, output


def main():
    parser = argparse.ArgumentParser(description="生成 WebMonitor 静态聚合页面（含人物归档）")
    parser.add_argument("--state-dir", default=str(ROOT / ".monitor_state"), help="状态目录")
    parser.add_argument("--history", default=str(ROOT / ".monitor_state" / "history.jsonl"), help="历史文件")
    parser.add_argument("--output", default=str(ROOT / "docs" / "status" / "index.html"), help="输出 HTML")
    args = parser.parse_args()
    n_tasks, n_archived, out = build(Path(args.state_dir), Path(args.history), Path(args.output))
    print("聚合页面已生成：{}（任务 {} 个，归档文章 {} 篇）".format(out, n_tasks, n_archived))


if __name__ == "__main__":
    main()
