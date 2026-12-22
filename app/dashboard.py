"""Read-only web dashboard: see what the agents are doing from any browser.

    python -m app.dashboard              # http://localhost:8080
Reads the same SQLite DB and log file the agents write (separate process, so it never disturbs them).
Optional password: set DASHBOARD_TOKEN, then open http://host:8080/?token=<value> once (a cookie remembers it).
"""
from __future__ import annotations

import hmac
import os
import sqlite3
from pathlib import Path

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from app.config import load_settings
from app.logging_setup import tail_log

settings = load_settings()
DB = settings.storage.db_path
LOG_DIR = Path(settings.storage.log_dir or Path(settings.storage.data_dir) / "logs")
TOKEN = os.environ.get("DASHBOARD_TOKEN", "")

app = FastAPI(title="Naukri Agent dashboard", docs_url=None, redoc_url=None)


def guard(request: Request, token: str = Query(""), dash_token: str = Cookie("")) -> None:
    if not TOKEN:
        return
    supplied = token or dash_token
    if not hmac.compare_digest(supplied.encode(), TOKEN.encode()):
        raise HTTPException(401, "add ?token=<DASHBOARD_TOKEN> to the URL")


def q(sql: str, args: tuple = ()) -> list[dict]:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/summary", dependencies=[Depends(guard)])
def summary() -> list[dict]:
    return q("select profile, status, count(*) n from jobs group by 1,2 order by 1,2")


@app.get("/api/applied", dependencies=[Depends(guard)])
def applied(profile: str = "", limit: int = 100) -> list[dict]:
    return q("select profile,title,company,location,score,reason,updated_at,url from jobs where status='applied' "
             "and (?='' or profile=?) order by updated_at desc limit ?", (profile, profile, limit))


@app.get("/api/recent", dependencies=[Depends(guard)])
def recent(limit: int = 60) -> list[dict]:
    return q("select profile,title,company,status,reason,updated_at from jobs order by updated_at desc limit ?", (limit,))


@app.get("/api/runs", dependencies=[Depends(guard)])
def runs(limit: int = 30) -> list[dict]:
    return q("select profile,kind,status,detail,created_at from run_log order by id desc limit ?", (limit,))


@app.get("/api/qa", dependencies=[Depends(guard)])
def qa(limit: int = 40) -> list[dict]:
    return q("select profile,question,answer,source,action,created_at from qa_log order by id desc limit ?", (limit,))


@app.get("/api/logs", dependencies=[Depends(guard)])
def logs(n: int = 80) -> list[dict]:
    return tail_log(LOG_DIR / "agent.log", min(n, 500))


PAGE = """<!doctype html><html><head><meta charset=utf-8><title>Naukri Agent</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>body{font:14px system-ui;margin:0;background:#0f1419;color:#e6e6e6}header{padding:12px 20px;background:#1a2230;display:flex;gap:16px;align-items:center}
h1{font-size:18px;margin:0}main{padding:16px 20px;display:grid;gap:16px}section{background:#1a2230;border-radius:8px;padding:12px 16px;overflow:auto}
h2{font-size:14px;margin:0 0 8px;color:#9ec1ff}table{border-collapse:collapse;width:100%}td,th{padding:4px 8px;border-bottom:1px solid #2a3547;text-align:left;vertical-align:top}
.applied{color:#5fd68a}.skipped,.failed{color:#e8a05a}.queued{color:#8ab4f8}.cards{display:flex;gap:10px;flex-wrap:wrap}
.card{background:#243044;border-radius:6px;padding:8px 12px;min-width:90px}.card b{font-size:20px;display:block}a{color:#8ab4f8}code{color:#bbb}</style></head>
<body><header><h1>Naukri Agent</h1><span id=ts></span></header><main>
<section><h2>Totals per profile</h2><div id=sum class=cards></div></section>
<section><h2>Applied (confirmed on the Naukri page / interest shared)</h2><div id=applied></div></section>
<section><h2>Latest job activity</h2><div id=recent></div></section>
<section><h2>Chatbot questions and answers</h2><div id=qa></div></section>
<section><h2>Runs</h2><div id=runs></div></section>
<section><h2>Live log</h2><pre id=logs style="max-height:320px;overflow:auto;margin:0;font-size:12px"></pre></section></main>
<script>
const E=s=>String(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const tbl=(rows,cols)=>'<table><tr>'+cols.map(c=>'<th>'+c+'</th>').join('')+'</tr>'+rows.map(r=>'<tr>'+cols.map(c=>{
 let v=r[c]; if(c==='title'&&r.url) return '<td><a target=_blank href="'+E(r.url)+'">'+E(v)+'</a></td>';
 if(c==='status') return '<td class="'+E(v)+'">'+E(v)+'</td>'; return '<td>'+E(v)+'</td>'}).join('')+'</tr>').join('')+'</table>';
const g=u=>fetch(u+(u.includes('?')?'&':'?')+location.search.slice(1)).then(r=>r.json());
async function load(){
 const s=await g('/api/summary'); const by={}; s.forEach(r=>(by[r.profile]=by[r.profile]||[]).push(r));
 document.getElementById('sum').innerHTML=Object.entries(by).map(([p,rs])=>'<div class=card><div>'+E(p)+'</div>'+rs.map(r=>'<div class="'+E(r.status)+'"><b>'+r.n+'</b>'+E(r.status)+'</div>').join('')+'</div>').join('');
 document.getElementById('applied').innerHTML=tbl(await g('/api/applied?limit=100'),['profile','title','company','location','updated_at']);
 document.getElementById('recent').innerHTML=tbl(await g('/api/recent'),['profile','title','company','status','reason','updated_at']);
 document.getElementById('qa').innerHTML=tbl(await g('/api/qa'),['profile','question','answer','source','action','created_at']);
 document.getElementById('runs').innerHTML=tbl(await g('/api/runs'),['profile','kind','status','detail','created_at']);
 const L=await g('/api/logs?n=80'); document.getElementById('logs').textContent=L.map(l=>(l.ts||l.time||'')+' '+(l.level||'')+' '+(l.msg||l.message||JSON.stringify(l))).join('\\n');
 document.getElementById('ts').textContent='updated '+new Date().toLocaleTimeString();
}
load(); setInterval(load,10000);
</script></body></html>"""


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(guard)])
def index(request: Request) -> HTMLResponse:
    resp = HTMLResponse(PAGE)
    t = request.query_params.get("token")
    if t and TOKEN:
        resp.set_cookie("dash_token", t, httponly=True, samesite="strict")
    return resp


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("DASHBOARD_HOST", "0.0.0.0"), port=int(os.environ.get("DASHBOARD_PORT", "8080")),
                log_level="warning")
