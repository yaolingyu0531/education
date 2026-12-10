"""FastAPI 应用：接口层。"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

from . import advice as advice_mod
from . import agent as agent_mod
from . import plans as plans_mod
from . import tickets as tickets_mod
from . import core, kb

app = FastAPI(title="学习支持与辅导协作 MVP", version=core.CONFIG["service"]["version"])


# ------------------------------------------------------------------ 鉴权
def current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    sess = core.resolve_token(token)
    if not sess:
        raise HTTPException(status_code=401, detail={"error": "unauthorized", "message": "缺少或无效的令牌"})
    return {"user": sess["user"], "role": sess["role"], "token": token}


def require(action: str):
    def dep(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
        if not core.can(user["role"], action):
            core.audit("rbac.denied", user["user"], user["role"], {"action": action})
            raise HTTPException(status_code=403,
                                detail={"error": "forbidden", "message": f"角色 {user['role']} 无权限：{action}"})
        return user
    return dep


class LoginIn(BaseModel):
    username: str
    password: str


class AdviceIn(BaseModel):
    student: str
    course: str = ""
    task: str = ""
    observations: List[str] = Field(default_factory=list)


class ConfirmIn(BaseModel):
    decision: str
    note: str = ""


class CreateUserIn(BaseModel):
    username: str
    password: str
    role: str
    name: str = ""


@app.post("/auth/login")
def login(body: LoginIn) -> Dict[str, Any]:
    users = core.load_users()
    meta = users.get(body.username)
    if not meta or not core.verify_password(body.password, meta["credential"]):
        core.audit("auth.failed", body.username, "", {"reason": "bad_credential"})
        raise HTTPException(status_code=401, detail={"error": "bad_credential", "message": "用户名或口令错误"})
    token = core.issue_token(body.username, meta["role"])
    core.audit("auth.login", body.username, meta["role"], {"name": meta["name"]})
    return {"token": token, "username": body.username, "role": meta["role"], "name": meta["name"],
            "permissions": core.permissions_of(meta["role"])}


@app.get("/me")
def me(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    meta = core.load_users().get(user["user"], {})
    return {"username": user["user"], "role": user["role"], "name": meta.get("name", ""),
            "student_id": meta.get("student_id", ""),
            "permissions": core.permissions_of(user["role"])}


class PlanIn(BaseModel):
    student_id: str = Field(min_length=1, max_length=40)
    course: str = Field(min_length=1, max_length=60)
    goal: str = Field(min_length=1, max_length=120)
    context: str = ""
    weeks: int = 4


class PlanUpdateIn(BaseModel):
    note: str | None = None
    goal: str | None = None
    plan: list | None = None


class TicketIn(BaseModel):
    course: str = Field(min_length=1, max_length=60)
    topic: str = Field(min_length=1, max_length=80)
    detail: str = Field(min_length=1, max_length=1000)
    student_id: str = ""


class FollowupIn(BaseModel):
    question: str = Field(min_length=1, max_length=300)


class TicketReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


FIELD_CN = {"course": "课程", "topic": "卡在哪一步", "detail": "经过", "text": "回复内容",
            "username": "用户名", "password": "口令", "student_id": "学生编号"}


@app.exception_handler(RequestValidationError)
def _validation_handler(request, exc: RequestValidationError):
    """把 FastAPI 的英文校验错误翻成学生看得懂的提示（修 D3）。"""
    msgs = []
    for err in exc.errors():
        field = err.get("loc", ["", ""])[-1]
        name = FIELD_CN.get(str(field), "内容")
        kind = err.get("type", "")
        if "too_short" in kind:
            msgs.append(f"{name}不能为空或太短")
        elif "too_long" in kind:
            msgs.append(f"{name}太长了，请精简一下")
        elif "missing" in kind:
            msgs.append(f"请填写{name}")
        else:
            msgs.append(f"{name}格式不对")
    message = "；".join(dict.fromkeys(msgs)) or "输入有问题，请检查后重试"
    return JSONResponse(status_code=422, content={"error": "invalid_input", "message": message})


@app.get("/health")
def health() -> Dict[str, Any]:
    try:
        idx = kb.load_index()
        graph = kb.load_graph()
        return {"ok": True, "chunks": len(idx["chunks"]), "graph": graph.stats(),
                "version": core.CONFIG["service"]["version"]}
    except FileNotFoundError:
        return {"ok": False, "reason": "索引未构建，请先运行 scripts/build_index.py"}


@app.get("/kb/search")
def kb_search(q: str = Query(..., min_length=1), k: int = 6,
              scope: str = Query("core", pattern="^(core|course|reference|all)$"),
              user: Dict[str, Any] = Depends(require("kb:search"))) -> Dict[str, Any]:
    hits = kb.search(q, max(1, min(k, 20)), scope=scope)
    core.audit("kb.search", user["user"], user["role"], {"q": q, "hits": len(hits)})
    return {"query": q, "hits": hits}


@app.get("/kb/docs")
def kb_docs(scope: str = Query("core", pattern="^(core|course|reference)$"),
            user: Dict[str, Any] = Depends(require("kb:search"))) -> Dict[str, Any]:
    return kb.docs(scope)


@app.get("/kb/context")
def kb_context(q: str, user: Dict[str, Any] = Depends(require("kb:search"))) -> Dict[str, Any]:
    return kb.retrieve_context(q)


@app.get("/graph/stats")
def graph_stats(user: Dict[str, Any] = Depends(require("graph:read"))) -> Dict[str, Any]:
    return kb.load_graph().stats()


@app.get("/graph/node/{nid}")
def graph_node(nid: str, user: Dict[str, Any] = Depends(require("graph:read"))) -> Dict[str, Any]:
    node = kb.load_graph().node(nid)
    if not node:
        raise HTTPException(status_code=404, detail={"error": "not_found"})
    return node


@app.get("/graph/neighbors/{nid}")
def graph_neighbors(nid: str, depth: int = 1,
                    user: Dict[str, Any] = Depends(require("graph:read"))) -> Dict[str, Any]:
    return kb.load_graph().neighbors(nid, depth)


@app.get("/wiki")
def wiki(user: Dict[str, Any] = Depends(require("graph:read"))) -> Dict[str, Any]:
    pages = kb.load_graph().wiki()
    return {"count": len(pages), "pages": pages}


@app.post("/advice")
def create_advice(body: AdviceIn, user: Dict[str, Any] = Depends(require("advice:draft"))) -> Dict[str, Any]:
    return advice_mod.draft(user["user"], body.model_dump())


@app.post("/agent/run")
def agent_run(body: AdviceIn, user: Dict[str, Any] = Depends(require("advice:draft"))) -> Dict[str, Any]:
    return agent_mod.run(user["user"], body.model_dump())


@app.get("/advice")
def list_advice(user: Dict[str, Any] = Depends(require("advice:read"))) -> Dict[str, Any]:
    store = advice_mod.load_advice()
    rows = sorted(store.values(), key=lambda x: x["created_at"], reverse=True)
    return {"count": len(rows), "items": rows}


@app.get("/advice/{aid}")
def get_advice(aid: str, user: Dict[str, Any] = Depends(require("advice:read"))) -> Dict[str, Any]:
    rec = advice_mod.load_advice().get(aid)
    if not rec:
        raise HTTPException(status_code=404, detail={"error": "not_found"})
    return rec


@app.post("/advice/{aid}/confirm")
def confirm_advice(aid: str, body: ConfirmIn,
                   user: Dict[str, Any] = Depends(require("advice:confirm"))) -> Dict[str, Any]:
    try:
        return advice_mod.confirm(user["user"], user["role"], aid, body.decision, body.note)
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found"})
    except PermissionError as exc:
        core.audit("advice.confirm_denied", user["user"], user["role"], {"id": aid, "reason": str(exc)})
        raise HTTPException(status_code=403, detail={"error": "self_sign_denied", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"error": "invalid_state", "message": str(exc)})


@app.get("/export/advice.csv")
def export_advice(user: Dict[str, Any] = Depends(require("export"))):
    """导出建议清单（CSV，UTF-8 BOM，Excel 可直接打开）。"""
    import csv
    import io
    from fastapi.responses import Response

    rows = advice_mod.export_rows()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "学生", "课程", "任务", "状态", "置信度", "拦截原因", "确认人"])
    for r in rows:
        writer.writerow([r["id"], r["student"], r["course"], r["task"], r["status"],
                         r["confidence"], r["blockers"], r["reviewer"]])
    core.audit("export.advice", user["user"], user["role"], {"rows": len(rows)})
    return Response(content=buf.getvalue().encode("utf-8-sig"),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="advice.csv"'})


@app.get("/my/requests")
def my_requests(user: Dict[str, Any] = Depends(require("self:read"))) -> Dict[str, Any]:
    """学生端：只返回自己的求助记录，且不暴露他人信息与内部置信度。"""
    meta = core.load_users().get(user["user"], {})
    sid = meta.get("student_id", "")
    rows = [r for r in advice_mod.export_rows() if sid and r["student"] == sid]
    items = [{
        "id": r["id"], "course": r["course"], "task": r["task"],
        "status": r["status"], "updated": "",
        "next": "助教已收到，正在跟进" if r["status"] in ("pending_confirmation", "approved")
                else ("需要补充具体描述" if r["status"] == "blocked" else "助教正在确认"),
    } for r in rows]
    return {"student": sid, "count": len(items), "items": items}


@app.post("/tickets")
def ticket_create(body: TicketIn, user: Dict[str, Any] = Depends(require("ticket:create"))) -> Dict[str, Any]:
    try:
        return tickets_mod.create(user["user"], body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_ticket", "message": str(exc)})


@app.get("/tickets/search")
def ticket_search(q: str = Query("", max_length=80), limit: int = Query(20, ge=1, le=50),
                  user: Dict[str, Any] = Depends(require("ticket:read"))) -> Dict[str, Any]:
    return tickets_mod.search(user["user"], user["role"], q, limit)


@app.get("/tickets")
def ticket_list(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                user: Dict[str, Any] = Depends(require("ticket:read"))) -> Dict[str, Any]:
    meta = core.load_users().get(user["user"], {})
    page = tickets_mod.list_for(user["user"], user["role"], meta.get("student_id", ""),
                                limit=limit, offset=offset)
    page["count"] = len(page["items"])
    return page


@app.get("/tickets/{tid}")
def ticket_get(tid: str, user: Dict[str, Any] = Depends(require("ticket:read"))) -> Dict[str, Any]:
    meta = core.load_users().get(user["user"], {})
    try:
        return tickets_mod.get(tid, user["user"], user["role"], meta.get("student_id", ""))
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "求助单不存在"})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": "forbidden", "message": str(exc)})


@app.post("/tickets/{tid}/reply")
def ticket_reply(tid: str, body: TicketReplyIn,
                 user: Dict[str, Any] = Depends(require("ticket:reply"))) -> Dict[str, Any]:
    try:
        return tickets_mod.reply(tid, user["user"], body.text)
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "求助单不存在"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_reply", "message": str(exc)})


@app.post("/tickets/{tid}/ai_suggest")
def ticket_ai_suggest(tid: str, user: Dict[str, Any] = Depends(require("ticket:ai"))) -> Dict[str, Any]:
    try:
        return tickets_mod.ai_suggest(tid, user["user"])
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "求助单不存在"})


@app.post("/tickets/{tid}/ai_answer")
def ticket_ai_answer(tid: str, user: Dict[str, Any] = Depends(require("ticket:ai"))) -> Dict[str, Any]:
    try:
        return tickets_mod.ai_answer(tid, user["user"])
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "求助单不存在"})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": "forbidden", "message": str(exc)})


@app.post("/tickets/{tid}/ai_followup")
def ticket_ai_followup(tid: str, body: FollowupIn,
                       user: Dict[str, Any] = Depends(require("ticket:ai"))) -> Dict[str, Any]:
    try:
        return tickets_mod.ai_followup(tid, user["user"], body.question)
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "求助单不存在"})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": "forbidden", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_question", "message": str(exc)})


@app.post("/plans")
def plan_draft(body: PlanIn, user: Dict[str, Any] = Depends(require("plan:create"))) -> Dict[str, Any]:
    try:
        return plans_mod.draft(user["user"], body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_plan", "message": str(exc)})


@app.get("/plans")
def plan_list(limit: int = Query(20, ge=1, le=50), student_id: str = "",
              user: Dict[str, Any] = Depends(require("plan:read"))) -> Dict[str, Any]:
    meta = core.load_users().get(user["user"], {})
    return plans_mod.list_for(user["user"], user["role"], student_id or meta.get("student_id", ""), limit)


@app.get("/plans/{pid}")
def plan_get(pid: str, user: Dict[str, Any] = Depends(require("plan:read"))) -> Dict[str, Any]:
    try:
        return plans_mod.get(pid, user["user"], user["role"])
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "方案不存在"})
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": "forbidden", "message": str(exc)})


@app.post("/plans/{pid}")
def plan_update(pid: str, body: PlanUpdateIn,
                user: Dict[str, Any] = Depends(require("plan:create"))) -> Dict[str, Any]:
    try:
        return plans_mod.update(pid, user["user"], body.model_dump(exclude_none=True))
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "方案不存在"})


@app.post("/plans/{pid}/publish")
def plan_publish(pid: str, user: Dict[str, Any] = Depends(require("plan:publish"))) -> Dict[str, Any]:
    try:
        return plans_mod.publish(pid, user["user"])
    except KeyError:
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "方案不存在"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "empty_plan", "message": str(exc)})


@app.get("/audit")
def read_audit(limit: int = 100,
               user: Dict[str, Any] = Depends(require("audit:read"))) -> Dict[str, Any]:
    return {"records": core.read_audit(limit)}


@app.get("/audit/verify")
def audit_verify(user: Dict[str, Any] = Depends(require("audit:read"))) -> Dict[str, Any]:
    return core.verify_audit()


@app.get("/events")
def events(limit: int = 50, user: Dict[str, Any] = Depends(require("audit:read"))) -> Dict[str, Any]:
    return {"events": core.read_events(limit)}


@app.get("/llm/status")
def llm_status(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    cfg = core.CONFIG.get("llm", {})
    info: Dict[str, Any] = {"enabled": cfg.get("enabled"), "model": cfg.get("model"),
                            "base_url": cfg.get("base_url"), "reachable": False, "models": []}
    try:
        with urllib.request.urlopen(cfg["base_url"].rstrip("/") + "/api/tags", timeout=5) as resp:
            data = json.loads(resp.read())
        names = [m.get("name", "") for m in data.get("models", [])]
        info["reachable"] = True
        info["models"] = names
        info["model_present"] = any((cfg.get("model") or "").split(":")[0] in n for n in names)
    except Exception as exc:  # noqa: BLE001
        info["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return info


@app.get("/stats")
def stats(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    store = advice_mod.load_advice()
    by_status: Dict[str, int] = {}
    for rec in store.values():
        by_status[rec["status"]] = by_status.get(rec["status"], 0) + 1
    return {"advice_total": len(store), "by_status": by_status,
            "graph": kb.load_graph().stats(), "chunks": len(kb.load_index()["chunks"]),
            "audit": core.verify_audit()}


@app.get("/admin/users")
def list_users(user: Dict[str, Any] = Depends(require("admin:users"))) -> Dict[str, Any]:
    users = core.load_users()
    return {"users": [{"username": k, "role": v["role"], "name": v.get("name", ""),
                       "created_at": v.get("created_at", "")} for k, v in users.items()]}


@app.post("/admin/users")
def create_user(body: CreateUserIn, user: Dict[str, Any] = Depends(require("admin:users"))) -> Dict[str, Any]:
    users = core.load_users()
    if body.username in users:
        raise HTTPException(status_code=409, detail={"error": "exists"})
    if body.role not in core.CONFIG["rbac"]["allow"]:
        raise HTTPException(status_code=422, detail={"error": "unknown_role"})
    users[body.username] = {"role": body.role, "name": body.name or body.username,
                            "credential": core.hash_password(body.password), "created_at": core.now()}
    core.save_users(users)
    core.audit("admin.user_created", user["user"], user["role"], {"username": body.username, "role": body.role})
    return {"ok": True, "username": body.username, "role": body.role}


def _ensure_index() -> None:
    """启动时确保索引存在且不比文档旧；多实例/无状态平台同样适用。"""
    index = os.path.join(core.path_of("runtime"), "index.json")
    docs = os.path.join(core.BASE, "..", "docs")
    try:
        need = (not os.path.exists(index))
        if not need and os.path.isdir(docs):
            index_m = os.path.getmtime(index)
            for root, _, files in os.walk(docs):
                for f in files:
                    if f.endswith((".md", ".txt", ".csv")) and os.path.getmtime(os.path.join(root, f)) > index_m:
                        need = True
                        break
                if need:
                    break
        if need:
            import subprocess
            subprocess.run([sys.executable, os.path.join(core.BASE, "scripts", "build_index.py")],
                           check=False, timeout=180)
    except Exception:  # noqa: BLE001 索引问题不应阻断服务启动
        pass


@app.on_event("startup")
def _startup() -> None:
    _ensure_index()


@app.get("/")
def index() -> FileResponse:
    # 禁止缓存：前端改动后刷新即可生效，避免旧 JS 残留导致“按钮没反应”
    return FileResponse(os.path.join(core.BASE, "web", "index.html"),
                        headers={"Cache-Control": "no-store, must-revalidate"})


@app.exception_handler(Exception)
def unhandled(_request, exc: Exception) -> JSONResponse:  # noqa: ANN001
    return JSONResponse(status_code=500, content={"error": "internal", "message": str(exc)[:300]})


@app.on_event("startup")
def _startup() -> None:
    core.ensure_dirs()
