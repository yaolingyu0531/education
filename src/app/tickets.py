"""求助单：学生提交、教师处理、AI 辅助两侧。

数据：data/runtime/tickets.json
状态：open（待处理）→ in_progress（处理中）→ answered（已回复）→ closed（已关闭）
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from . import advice as advice_mod
from . import core, kb, policy

TICKET_PATH = lambda: os.path.join(core.path_of("runtime"), "tickets.json")

STATUS_LABEL = {
    "open": "待处理",
    "in_progress": "处理中",
    "answered": "已回复",
    "closed": "已关闭",
}


def load() -> Dict[str, Dict[str, Any]]:
    path = TICKET_PATH()
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save(data: Dict[str, Dict[str, Any]]) -> None:
    path = TICKET_PATH()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _public(t: Dict[str, Any], for_teacher: bool) -> Dict[str, Any]:
    base = {
        "id": t["id"], "course": t.get("course", ""), "topic": t.get("topic", ""),
        "detail": t.get("detail", ""), "status": t["status"],
        "status_label": STATUS_LABEL.get(t["status"], t["status"]),
        "created_at": t.get("created_at", ""), "updated_at": t.get("updated_at", ""),
        "reply": t.get("reply", ""), "replied_by": t.get("replied_by", ""),
    }
    if for_teacher:
        base["student_id"] = t.get("student_id", "")
        base["ai_draft"] = t.get("ai_draft", "")
        base["ai_used"] = t.get("ai_used", False)
    return base


def create(actor: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    course = str(payload.get("course", "")).strip()
    topic = str(payload.get("topic", "")).strip()
    detail = str(payload.get("detail", "")).strip()
    meta = core.load_users().get(actor, {})
    student_id = (str(payload.get("student_id", "")).strip()
                  or str(meta.get("student_id", "")).strip() or actor)

    problems = []
    if not course:
        problems.append("请选择或填写课程")
    if not topic:
        problems.append("请写明卡在哪一步")
    if len(detail) < 10:
        problems.append("请把经过写具体一些（至少 10 个字）")
    verdict = policy.evaluate(detail, topic)
    if verdict["flags"]["sensitive"]:
        problems.append("内容涉及隐私属性，请去掉后再提交")
    if problems:
        raise ValueError("；".join(problems))

    data = load()
    tid = "tk_" + uuid.uuid4().hex[:10]
    now = core.now()
    record = {
        "id": tid, "student_id": student_id, "course": course, "topic": topic,
        "detail": detail, "status": "open",
        "created_at": now, "updated_at": now,
        "reply": "", "replied_by": "", "ai_draft": "", "ai_used": False,
        "history": [{"at": now, "by": actor, "action": "create"}],
    }
    data[tid] = record
    save(data)
    core.append_event("ticket.created", {"id": tid, "course": course}, actor)
    core.audit("ticket.create", actor, "", {"id": tid})
    return _public(record, True)


def list_for(actor: str, role: str, student_id: str = "") -> List[Dict[str, Any]]:
    data = load()
    items = sorted(data.values(), key=lambda x: x.get("created_at", ""), reverse=True)
    if role == "student":
        items = [t for t in items if t.get("student_id") == (student_id or actor)]
        return [_public(t, False) for t in items]
    if role == "teacher":
        return [_public(t, True) for t in items if t["status"] in ("open", "in_progress", "answered")]
    return [_public(t, True) for t in items]


def get(ticket_id: str, actor: str, role: str, student_id: str = "") -> Dict[str, Any]:
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)
    if role == "student" and t.get("student_id") != (student_id or actor):
        raise PermissionError("只能查看自己的求助")
    return _public(t, role != "student")


def reply(ticket_id: str, actor: str, text: str) -> Dict[str, Any]:
    text = (text or "").strip()
    if len(text) < 4:
        raise ValueError("回复内容太短")
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)
    now = core.now()
    t["reply"] = core.mask(text)
    t["replied_by"] = actor
    t["status"] = "answered"
    t["updated_at"] = now
    t.setdefault("history", []).append({"at": now, "by": actor, "action": "reply"})
    data[ticket_id] = t
    save(data)
    core.append_event("ticket.replied", {"id": ticket_id}, actor)
    core.audit("ticket.reply", actor, "", {"id": ticket_id})
    return _public(t, True)


def _llm(prompt: str, num: int = 260) -> Optional[str]:
    cfg = core.CONFIG.get("llm", {})
    if not cfg.get("enabled"):
        return None
    import urllib.request
    body = json.dumps({"model": cfg["model"], "prompt": prompt, "stream": False,
                       "think": False, "options": {"temperature": 0.3, "num_predict": num}}).encode()
    req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/api/generate", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=min(cfg.get("timeout", 60), 90)) as resp:
            return json.loads(resp.read()).get("response", "").strip() or None
    except Exception:  # noqa: BLE001
        return None


def ai_suggest(ticket_id: str, actor: str) -> Dict[str, Any]:
    """教师侧：AI 给一条处理建议草稿（不直接发给学生）。"""
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)

    draft = advice_mod.draft(actor, {
        "student": t.get("student_id", ""),
        "course": t.get("course", ""),
        "task": t.get("topic", ""),
        "observations": [t.get("detail", "")],
    })
    lines = []
    for s in (draft.get("suggestions") or [])[:3]:
        lines.append(s.get("action", ""))
    answer = "\n".join(lines).strip()
    if not answer:
        answer = "信息还不够，建议先向学生确认：哪一天、想做什么、卡在哪里。"
    now = core.now()
    t["ai_draft"] = answer
    t["ai_used"] = bool(draft.get("suggestions"))
    t["updated_at"] = now
    t.setdefault("history", []).append({"at": now, "by": actor, "action": "ai_suggest"})
    data[ticket_id] = t
    save(data)
    core.audit("ticket.ai_suggest", actor, "", {"id": ticket_id, "used": t["ai_used"]})
    return {"draft": answer, "status": draft.get("status"),
            "citations": draft.get("citations", {}), "blockers": draft.get("blockers", [])}


def ai_answer(ticket_id: str, actor: str) -> Dict[str, Any]:
    """学生侧：AI 先答一版（FAQ 检索 + 可选模型），并明确说明这是自动回答。"""
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)
    meta = core.load_users().get(actor, {})
    sid = str(meta.get("student_id", "")).strip() or actor
    if t.get("student_id") != sid:
        raise PermissionError("只能对自己的求助提问")

    query = " ".join(x for x in (t.get("course", ""), t.get("topic", ""), t.get("detail", "")) if x)
    hits = kb.search(query, 3, scope="all")
    evidence = [{"heading": h.get("heading", ""), "path": h.get("path", ""),
                 "text": (h.get("text") or "")[:180]} for h in hits]

    prompt = (
        "你是课程助手的自动回复。用 3 句话以内回答学生，语气平和，不要下结论。\n"
        f"课程：{t.get('course','')}\n问题：{t.get('topic','')}\n经过：{t.get('detail','')}\n"
        f"可参考资料：{'；'.join(e['text'] for e in evidence)[:600]}\n只输出回答正文。"
    )
    answer = _llm(prompt)
    mode = "llm" if answer else "rule"
    if not answer:
        snippet = re.sub(r"[|#>*`]", " ", evidence[0]["text"]) if evidence else ""
        snippet = re.sub(r"\s+", " ", snippet).strip()
        snippet = snippet.split("。")[0][:80]
        if snippet:
            answer = (f"材料里有一段可能对你有用：{snippet}。"
                      f"还看不懂的话，把卡住的那一步写给我，助教会跟进。")
        else:
            answer = "我没找到直接对应的材料。建议把卡住的步骤写清楚，助教会尽快跟进。"

    core.audit("ticket.ai_answer", actor, "student", {"id": ticket_id, "mode": mode})
    return {"answer": answer, "mode": mode, "evidence": evidence,
            "note": "这是自动回答，最终以助教回复为准。"}
