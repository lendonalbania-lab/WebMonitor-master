#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成静态聚合页面（默认 docs/status/index.html）。

内容：
  1. 监控任务卡片
  2. 人物归档：合并多个来源的同名文章，按时间倒序；并区分「本人文章 / 他人相关」

归档写入 .monitor_state/archive_<key>.json（含 author / own 字段），由工作流自动提交，
即使文章从列表页消失也会保留。作者缺失时会抓取详情页补全（每次运行有数量上限）。
"""
import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

ARCHIVE_GROUPS = [
    {
        "key": "haiguisheng",
        "title": "郝贵生文章归档",
        "person": "郝贵生",
        "keywords": ["郝贵生", "haiguisheng"],
    },
]


def clean(text, limit=0):
    s = " ".join(str(text or "").replace("\xa0", " ").split()).strip()
    return s[:limit] if limit else s


def _norm_url(url):
    return (url or "").strip().split("#")[0]


def _source_label(task_name, task_id=""):
    text = (task_name or "") + " " + (task_id or "")
    if "民族复兴网" in text or "mzfxw" in text:
        return "民族复兴网"
    if "红歌会" in text or "szhgh" in text:
        return "红歌会网"
    return task_name or task_id or "其他"


# --------------------------------------------------------------------------- #
# 作者与「本人/他人」判定
# --------------------------------------------------------------------------- #
OTHER_MARKERS = re.compile(r"读后感|读后|学习体会|心得体会|有感|浅析|评析|赏析|读后感")


def classify_own(title, author, person):
    t = clean(title)
    a = clean(author)
    by_author = person in a if a else False
    by_title = bool(re.search(r"(^|[|｜、,，]\s*){}\s*[：:]".format(re.escape(person)), t))
    if not by_title and t.startswith(person):
        by_title = True
    others_marker = bool(OTHER_MARKERS.search(t))
    if by_author:
        return True
    return by_title and not others_marker


def _http_get(url):
    import requests

    resp = requests.get(url, headers={"User-Agent": UA}, timeout=15)
    resp.raise_for_status()
    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def extract_author(url, html):
    try:
        from parsel import Selector
    except Exception:
        return ""
    sel = Selector(text=html)
    meta = sel.xpath("//meta[@name='author']/@content").get()
    if meta and clean(meta):
        return clean(meta, 30)
    line = " ".join(
        sel.xpath("//*[contains(@class,'info_text') and contains(@class,'line1')]//text()").getall()
    )
    m = re.search(r"作者[:：]\s*([^\s|｜/]+)", line)
    if m:
        return clean(m.group(1), 30)
    cand = sel.xpath("//*[contains(@class,'author')]//text()").getall()
    if cand:
        value = clean(" ".join(cand), 30)
        if value:
            return value
    body = " ".join(sel.xpath("//body//text()").getall())
    m = re.search(r"作者[:：]\s*([^\s|｜/<]{1,20})", body)
    if m:
        return clean(m.group(1), 30)
    return ""


def enrich_authors(items, limit):
    """为缺少作者的条目抓取详情页补全（每次最多 limit 个）。"""
    used = 0
    for it in items:
        if it.get("author") or it.get("author_checked") or used >= limit:
            continue
        if not it.get("url"):
            it["author_checked"] = True
            continue
        try:
            it["author"] = extract_author(it["url"], _http_get(it["url"]))
        except Exception:
            it["author"] = ""
        it["author_checked"] = True
        used += 1
    return used


# --------------------------------------------------------------------------- #
# 读取状态 / 归档
# --------------------------------------------------------------------------- #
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
                    {"title": r.get("title", ""), "url": r.get("url", ""), "date": r.get("date", "")}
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


def collect_group_items(tasks, group, state_dir: Path):
    matched_ids = set()
    for t in tasks:
        text = (t["name"] or "") + " " + (t["id"] or "")
        if any(k.lower() in text.lower() for k in group["keywords"]):
            matched_ids.add(t["id"])
    items = []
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
                    "title": clean(rec.get("title")),
                    "url": rec.get("url", ""),
                    "date": (rec.get("date") or "")[:16],
                    "source": source,
                    "task_id": data.get("id"),
                    "author": clean(rec.get("author")),
                    "summary": clean(rec.get("summary"), 160),
                }
            )
    return items


def merge_archive(archive_file: Path, group, fresh_items):
    existing = []
    if archive_file.exists():
        try:
            existing = json.loads(archive_file.read_text(encoding="utf-8")).get("items") or []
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
                "author": it.get("author", ""),
                "author_checked": it.get("author_checked", False),
                "summary": it.get("summary", ""),
            }
        else:
            # 补全已有记录里缺失的作者
            cur = by_url[url]
            if not cur.get("author") and it.get("author"):
                cur["author"] = it.get("author")
    items = list(by_url.values())
    items.sort(key=lambda x: (x.get("date") or "", x.get("title") or ""), reverse=True)
    return items, archive_file


def build(state_dir: Path, output: Path, enrich_limit: int = 15):
    tasks = load_tasks(state_dir)
    archives = []
    for group in ARCHIVE_GROUPS:
        fresh = collect_group_items(tasks, group, state_dir)
        archive_file = state_dir / "archive_{}.json".format(group["key"])
        items, _ = merge_archive(archive_file, group, fresh)
        enrich_authors(items, enrich_limit)
        for it in items:
            it["own"] = classify_own(it.get("title"), it.get("author"), group["person"])
        items.sort(key=lambda x: (x.get("date") or "", x.get("title") or ""), reverse=True)
        archive_file.write_text(
            json.dumps(
                {
                    "key": group["key"],
                    "title": group["title"],
                    "person": group["person"],
                    "updated": datetime.now(CST).isoformat(timespec="seconds"),
                    "items": items,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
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
    return len(tasks), archives, output


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>WebMonitor 监控面板</title>
<style>
  :root{--bg:#0f1115;--panel:#171a21;--panel2:#1e222b;--text:#e6e8ee;--muted:#8b93a7;--accent:#4f8cff;--ok:#3ddc97;--warn:#ffb454;--line:#2a2f3a;}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue","PingFang SC","Microsoft YaHei",sans-serif}
  a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
  header{padding:22px 20px 10px;max-width:1200px;margin:0 auto}
  h1{margin:0;font-size:22px;letter-spacing:.5px}.sub{color:var(--muted);font-size:13px;margin-top:6px}
  .wrap{max-width:1200px;margin:0 auto;padding:10px 20px 60px}
  .stats{display:flex;gap:14px;flex-wrap:wrap;margin:16px 0 20px}
  .stat{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 18px;min-width:120px}
  .stat b{display:block;font-size:22px}.stat span{color:var(--muted);font-size:12px}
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
  .badge.own{color:#8ef0c0;border-color:rgba(61,220,151,.4);background:rgba(61,220,151,.12)}
  .badge.other{color:#ffc98a;border-color:rgba(255,180,84,.35);background:rgba(255,180,84,.10)}
  .meta{color:var(--muted);font-size:12px;display:flex;gap:10px;flex-wrap:wrap}
  .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-right:5px;vertical-align:middle}
  .items{list-style:none;margin:4px 0 0;padding:0;border-top:1px dashed var(--line)}
  .items li{padding:6px 0;border-bottom:1px dashed var(--line);font-size:13px}
  .items li:last-child{border-bottom:0}.items .d{color:var(--muted);font-size:11px;margin-left:6px}
  .empty{color:var(--muted);font-size:13px;padding:10px 0}
  .archive{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:8px 18px 16px}
  .archive h3{margin:14px 0 6px;font-size:15px}
  .year{color:var(--muted);font-size:13px;font-weight:600;margin:16px 0 6px;border-bottom:1px solid var(--line);padding-bottom:4px}
  .entry{display:flex;gap:10px;padding:8px 0;border-bottom:1px dashed var(--line);align-items:baseline;flex-wrap:wrap}
  .entry:last-child{border-bottom:0}
  .entry .date{color:var(--muted);font-family:ui-monospace,Consolas,monospace;font-size:12px;white-space:nowrap;min-width:86px}
  .entry .t{flex:1;min-width:220px}
  .entry .who{font-size:11px;color:var(--muted)}
  footer{color:var(--muted);font-size:12px;text-align:center;padding:20px}
  @media(prefers-color-scheme:light){:root{--bg:#f5f7fb;--panel:#fff;--panel2:#f0f3f9;--text:#1a1f2b;--muted:#667085;--line:#e3e8f0;--accent:#2563eb}}
</style>
</head>
<body>
<header>
  <h1>WebMonitor 监控面板</h1>
  <div class="sub">监控任务状态 + 人物文章归档（本人 / 他人）· 每 5 分钟自动刷新 · 生成于 <span id="generated"></span></div>
</header>
<div class="wrap">
  <div class="stats" id="stats"></div>
  <div class="controls">
    <input type="search" id="q" placeholder="搜索标题 / 作者 / 来源 / 关键词…">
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
const state = { source: "all", kind: "all", q: "" };

function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function fmtTime(ts){return esc(ts?ts.replace("T"," ").slice(0,16):"");}

function renderStats(){
  const archived = DATA.archives.reduce((n,a)=>n+a.items.length,0);
  const own = DATA.archives.reduce((n,a)=>n+a.items.filter(i=>i.own).length,0);
  const other = archived - own;
  const lastRun = DATA.tasks.map(t=>t.last_run).filter(Boolean).sort().pop()||"";
  document.getElementById("generated").textContent = DATA.generated;
  document.getElementById("stats").innerHTML = [
    ["监控任务",DATA.tasks.length],["本人文章",own],["他人相关",other],["最近运行",fmtTime(lastRun)],
  ].map(([k,v])=>`<div class="stat"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join("");
}

function renderChips(){
  const sources=[];DATA.archives.forEach(a=>a.items.forEach(i=>{if(i.source&&sources.indexOf(i.source)<0)sources.push(i.source);}));
  const el=document.getElementById("chips");
  const kindChips=[["all","全部"],["own","本人"],["other","他人"]];
  el.innerHTML = kindChips.map(([k,l])=>`<span class="chip kind${k==='all'?' active':''}" data-kind="${k}">${l}</span>`).join("")
    + `<span style="width:8px"></span>`
    + [`<span class="chip src active" data-s="all">全部来源</span>`].concat(sources.map(s=>`<span class="chip src" data-s="${esc(s)}">${esc(s)}</span>`)).join("");
  el.querySelectorAll(".chip.kind").forEach(c=>c.onclick=()=>{state.kind=c.dataset.kind;el.querySelectorAll(".chip.kind").forEach(x=>x.classList.toggle("active",x===c));renderArchives();});
  el.querySelectorAll(".chip.src").forEach(c=>c.onclick=()=>{state.source=c.dataset.s;el.querySelectorAll(".chip.src").forEach(x=>x.classList.toggle("active",x===c));renderArchives();});
}

function renderTasks(){
  const el=document.getElementById("tasks");
  if(!DATA.tasks.length){el.innerHTML=`<div class="empty">暂无任务</div>`;return;}
  el.innerHTML=DATA.tasks.map(t=>{
    const items=(t.latest||[]).map(i=>`<li><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title||i.url)}</a><span class="d">${esc(i.date)}</span></li>`).join("");
    return `<div class="card"><div class="top"><div class="name">${esc(t.name)}</div><span class="badge mode">${esc(t.mode||"")}</span></div>
      <div class="meta"><span><span class="dot"></span>${esc(t.last_count)} 条</span><span>运行：${fmtTime(t.last_run)}</span></div>
      <div class="meta"><a href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.url)}</a></div>
      ${items?`<ul class="items">${items}</ul>`:`<div class="empty">暂无条目</div>`}</div>`;
  }).join("");
}

function matchItem(i){
  if(state.source!=="all"&&i.source!==state.source)return false;
  if(state.kind==="own"&&!i.own)return false;
  if(state.kind==="other"&&i.own)return false;
  if(!state.q)return true;
  const q=state.q.toLowerCase();
  return [i.title,i.author,i.summary,i.source,i.url].join(" ").toLowerCase().includes(q);
}

function renderArchives(){
  const el=document.getElementById("archives");
  if(!DATA.archives.length){el.innerHTML=`<div class="empty">暂无归档</div>`;return;}
  el.innerHTML=DATA.archives.map(a=>{
    const items=a.items.filter(matchItem);
    const ownN=a.items.filter(i=>i.own).length;
    let inner="",lastYear=null;
    items.forEach(i=>{
      const y=(i.date||"").slice(0,4)||"未知";
      if(y!==lastYear){inner+=`<div class="year">${esc(y)}</div>`;lastYear=y;}
      const badge=i.own?`<span class="badge own">本人</span>`:`<span class="badge other">他人</span>`;
      const who=i.author?`<span class="who">作者：${esc(i.author)}</span>`:`<span class="who">作者未知</span>`;
      inner+=`<div class="entry"><span class="date">${esc(i.date||"")}</span>
        <span class="t"><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title||i.url)}</a></span>
        ${badge}<span class="badge">${esc(i.source||"")}</span>${who}</div>`;
    });
    if(!items.length)inner=`<div class="empty">没有匹配的文章</div>`;
    return `<div class="archive"><h3>${esc(a.title)} <span class="badge">共 ${a.items.length} 篇</span> <span class="badge own">本人 ${ownN}</span> <span class="badge other">他人 ${a.items.length-ownN}</span></h3>${inner}</div>`;
  }).join("");
}

document.getElementById("q").addEventListener("input",e=>{state.q=e.target.value.trim();renderArchives();});
renderStats();renderChips();renderTasks();renderArchives();
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="生成 WebMonitor 静态聚合页面（含人物归档，区分本人/他人）")
    parser.add_argument("--state-dir", default=str(ROOT / ".monitor_state"))
    parser.add_argument("--output", default=str(ROOT / "docs" / "status" / "index.html"))
    parser.add_argument("--enrich-max", type=int, default=15, help="每次最多补全多少个作者（0 表示不补全）")
    args = parser.parse_args()
    n_tasks, archives, out = build(Path(args.state_dir), Path(args.output), args.enrich_max)
    archived = sum(len(a["items"]) for a in archives)
    own = sum(sum(1 for i in a["items"] if i["own"]) for a in archives)
    print(
        "聚合页面已生成：{}（任务 {} 个，归档 {} 篇：本人 {} / 他人 {}）".format(
            out, n_tasks, archived, own, archived - own
        )
    )


if __name__ == "__main__":
    main()
