"""学习方案：教师为学生定制，发布后学生可见。

数据：data/runtime/plans.json
状态：draft（草稿，仅教师可见）→ published（已发布，学生可见）
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from . import core

PLAN_PATH = lambda: os.path.join(core.path_of("runtime"), "plans.json")

WEEK_THEMES = [
    ("诊断与补齐", "先找出具体卡点，把缺的基础补上"),
    ("方法训练", "针对卡点练一类题/一类操作，练到能复述步骤"),
    ("综合应用", "把前面练的串起来做完整任务，记录每步耗时"),
    ("复盘与自测", "自己出三道题检验，错的地方回到第 2 周重练"),
]


def load() -> Dict[str, Dict[str, Any]]:
    path = PLAN_PATH()
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save(data: Dict[str, Dict[str, Any]]) -> None:
    path = PLAN_PATH()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _public(p: Dict[str, Any], for_teacher: bool) -> Dict[str, Any]:
    base = {
        "id": p["id"], "course": p.get("course", ""), "goal": p.get("goal", ""),
        "weeks": p.get("weeks", 4), "plan": p.get("plan", []), "note": p.get("note", ""),
        "status": p.get("status", "draft"), "created_at": p.get("created_at", ""),
        "published_at": p.get("published_at", ""),
    }
    if for_teacher:
        base["student_id"] = p.get("student_id", "")
        base["context"] = p.get("context", "")
        base["created_by"] = p.get("created_by", "")
    return base


def _llm_plan(student_id: str, course: str, goal: str, context: str, weeks: int) -> Optional[List[Dict[str, Any]]]:
    cfg = core.CONFIG.get("llm", {})
    if not cfg.get("enabled"):
        return None
    import urllib.request
    prompt = (
        f"给一名学生制定 {weeks} 周学习方案。课程：{course}；目标：{goal}；当前情况：{context}。"
        '只输出 JSON：{"weeks":[{"week":1,"focus":"...","tasks":["...","..."]}, ...]}，'
        f"共 {weeks} 项，每项 2-3 个具体任务，任务要能当天完成。"
    )
    try:
        body = json.dumps({"model": cfg["model"], "prompt": prompt, "stream": False,
                           "format": "json", "think": False,
                           "options": {"temperature": 0.3, "num_predict": 700}}).encode()
        req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/api/generate", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=min(cfg.get("timeout", 120), 120)) as resp:
            raw = json.loads(resp.read()).get("response", "")
        data = json.loads(raw)
        weeks_out = data.get("weeks") or []
        plan = []
        for i, w in enumerate(weeks_out[:weeks], 1):
            tasks = [str(t).strip() for t in (w.get("tasks") or []) if str(t).strip()][:3]
            if not tasks:
                continue
            plan.append({"week": i, "focus": str(w.get("focus", "")).strip()[:40], "tasks": tasks})
        return plan if len(plan) >= 2 else None
    except Exception:  # noqa: BLE001
        return None


def _rule_plan(course: str, goal: str, context: str, weeks: int) -> List[Dict[str, Any]]:
    """没有模型时按模板生成：每周一个主题 + 三条可执行任务。"""
    focus = (goal or course or "本课程").strip()
    ctx = (context or "").strip()
    plan = []
    for i in range(weeks):
        theme, hint = WEEK_THEMES[i % len(WEEK_THEMES)]
        tasks = [
            f"用 20 分钟整理「{focus}」里自己最不确定的 3 个点，写成一句话。",
            f"按{hint}做 1 组练习（3-5 题或 1 个小任务），做完对照答案标出错处。",
            "把错处和卡住的那一步发给助教，约定下一次检查时间。",
        ]
        if i == 0 and ctx:
            tasks[0] = f"先把情况说清：{ctx[:40]}；再列出最不确定的 3 个点。"
        plan.append({"week": i + 1, "focus": f"{theme}：{focus[:20]}", "tasks": tasks})
    return plan


def draft(actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    student_id = str(payload.get("student_id", "")).strip()
    course = str(payload.get("course", "")).strip()
    goal = str(payload.get("goal", "")).strip()
    context = str(payload.get("context", "")).strip()
    weeks = int(payload.get("weeks", 4) or 4)
    weeks = max(2, min(weeks, 8))

    problems = []
    if not student_id:
        problems.append("请填写学生编号")
    if not course:
        problems.append("请填写课程")
    if not goal:
        problems.append("请写明目标（例如：期末达到 75 分 / 能独立完成点检）")
    if problems:
        raise ValueError("；".join(problems))

    plan = _llm_plan(student_id, course, goal, context, weeks) or _rule_plan(course, goal, context, weeks)
    now = core.now()
    pid = "pl_" + uuid.uuid4().hex[:10]
    record = {
        "id": pid, "student_id": student_id, "course": course, "goal": goal,
        "context": core.mask(context) if context else "", "weeks": weeks,
        "plan": plan, "note": "", "status": "draft",
        "created_by": actor, "created_at": now, "published_at": "",
    }
    data = load()
    data[pid] = record
    save(data)
    core.audit("plan.draft", actor, "", {"id": pid, "weeks": weeks, "items": len(plan)})
    return _public(record, True)


def update(pid: str, actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    data = load()
    p = data.get(pid)
    if not p:
        raise KeyError(pid)
    if p.get("status") == "published" and payload.get("note") is None:
        pass
    if "note" in payload:
        p["note"] = str(payload.get("note", ""))[:800]
    if "goal" in payload and str(payload["goal"]).strip():
        p["goal"] = str(payload["goal"]).strip()[:120]
    if isinstance(payload.get("plan"), list) and payload["plan"]:
        weeks = []
        for i, w in enumerate(payload["plan"][:8], 1):
            tasks = [str(t).strip() for t in (w.get("tasks") or []) if str(t).strip()][:4]
            if tasks:
                weeks.append({"week": i, "focus": str(w.get("focus", ""))[:40], "tasks": tasks})
        if weeks:
            p["plan"] = weeks
            p["weeks"] = len(weeks)
    data[pid] = p
    save(data)
    core.audit("plan.update", actor, "", {"id": pid})
    return _public(p, True)


def publish(pid: str, actor: str) -> Dict[str, Any]:
    data = load()
    p = data.get(pid)
    if not p:
        raise KeyError(pid)
    if not p.get("plan"):
        raise ValueError("方案还是空的，先生成或填写内容")
    p["status"] = "published"
    p["published_at"] = core.now()
    data[pid] = p
    save(data)
    core.append_event("plan.published", {"id": pid, "student": p.get("student_id")}, actor)
    core.audit("plan.publish", actor, "", {"id": pid, "student": p.get("student_id")})
    return _public(p, True)


def list_for(actor: str, role: str, student_id: str = "", limit: int = 20) -> Dict[str, Any]:
    data = load()
    items = sorted(data.values(), key=lambda x: x.get("created_at", ""), reverse=True)
    if role == "student":
        meta = core.load_users().get(actor, {})
        sid = str(meta.get("student_id", "")).strip() or actor
        items = [p for p in items if p.get("student_id") == sid and p.get("status") == "published"]
        return {"total": len(items), "items": [_public(p, False) for p in items[:limit]]}
    if student_id:
        items = [p for p in items if p.get("student_id") == student_id]
    return {"total": len(items), "items": [_public(p, True) for p in items[:limit]]}


def get(pid: str, actor: str, role: str) -> Dict[str, Any]:
    data = load()
    p = data.get(pid)
    if not p:
        raise KeyError(pid)
    if role == "student":
        meta = core.load_users().get(actor, {})
        sid = str(meta.get("student_id", "")).strip() or actor
        if p.get("student_id") != sid or p.get("status") != "published":
            raise PermissionError("只能查看发给自己的方案")
        return _public(p, False)
    return _public(p, True)
