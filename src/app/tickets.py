"""求助单：学生提交、教师处理、AI 辅助两侧。

数据：data/runtime/tickets.json
状态：open（待处理）→ in_progress（处理中）→ answered（已回复）→ closed（已关闭）
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from . import advice as advice_mod
from . import core, kb, policy

_LAST_META: Dict[str, Any] = {"mode": "none", "tokens": 0, "elapsed_ms": 0}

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


def list_for(actor: str, role: str, student_id: str = "",
             limit: int = 20, offset: int = 0) -> Dict[str, Any]:
    data = load()
    items = sorted(data.values(), key=lambda x: x.get("created_at", ""), reverse=True)
    if role == "student":
        items = [t for t in items if t.get("student_id") == (student_id or actor)]
    elif role == "teacher":
        items = [t for t in items if t["status"] in ("open", "in_progress", "answered")]
    total = len(items)
    page = items[offset:offset + limit]
    return {"total": total, "limit": limit, "offset": offset,
            "items": [_public(t, role != "student") for t in page]}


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


META_MARKERS = (
    "我需要", "材料中", "材料原文", "材料里", "问题：", "经过：", "课程材料", "课程是",
    "用户说", "用户是", "让我", "让我们", "首先", "关键点", "注意：", "检查材料", "思考",
    "输出：", "要求：", "用3-4句", "只输出正文",
)


def _llm_json(prompt: str, num: int = 320) -> Optional[str]:
    """强制 JSON 输出，只取 answer 字段；记录 token 数与耗时供审计（D7）。"""
    global _LAST_META
    _LAST_META = {"mode": "llm", "tokens": 0, "elapsed_ms": 0}
    cfg = core.CONFIG.get("llm", {})
    if not cfg.get("enabled"):
        _LAST_META["mode"] = "disabled"
        return None
    # 优先使用可选框架 LiteLLM；失败/未安装时继续走下面的原生调用
    try:
        from . import llm as llm_fw
        got = llm_fw.complete(prompt, num=num, json_mode=True)
        if got:
            raw = (got.get("text") or "").strip()
            data = json.loads(raw) if raw.startswith("{") else {}
            answer = str(data.get("answer", "")).strip()
            if len(answer) >= 15 and not any(m in answer for m in META_MARKERS):
                _LAST_META["tokens"] = got.get("tokens", 0)
                _LAST_META["elapsed_ms"] = got.get("elapsed_ms", 0)
                return answer
    except Exception:  # noqa: BLE001
        pass
    base = cfg["base_url"].rstrip("/")
    t0 = time.time()
    try:
        body = json.dumps({
            "model": cfg["model"], "prompt": prompt, "stream": False,
            "format": "json", "think": False,
            "options": {"temperature": 0.2, "num_predict": num},
        }).encode()
        req = urllib.request.Request(base + "/api/generate", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=min(cfg.get("timeout", 120), 120)) as resp:
            outer = json.loads(resp.read())
        _LAST_META["tokens"] = int(outer.get("eval_count", 0) or 0)
        raw = outer.get("response", "")
        data = json.loads(raw) if raw.strip().startswith("{") else {}
        answer = str(data.get("answer", "")).strip()
        if len(answer) < 15 or any(m in answer for m in META_MARKERS):
            return None
        return answer
    except Exception:  # noqa: BLE001
        return None
    finally:
        _LAST_META["elapsed_ms"] = int((time.time() - t0) * 1000)


def _strip_thinking(text: str) -> str:
    """把模型自述/推理句剔掉，只留能直接发给学生的话；洗不干净就返回空，交给规则答案。"""
    if not text:
        return ""
    keep = []
    for sent in re.split(r"(?<=[。！？\n])", text):
        t = sent.strip()
        if not t:
            continue
        if any(m in t for m in META_MARKERS):
            continue
        if len(t) < 8:
            continue
        keep.append(t)
        if len(keep) >= 3:
            break
    out = "".join(keep).strip()
    return out if len(out) >= 20 else ""


def _llm(prompt: str, num: int = 260) -> Optional[str]:
    """优先走 /api/chat：思考放进独立字段，content 才是答案（修 D1）。"""
    cfg = core.CONFIG.get("llm", {})
    if not cfg.get("enabled"):
        return None
    # 可选框架优先；失败即回退原生调用
    try:
        from . import llm as llm_fw
        got = llm_fw.complete(prompt, num=max(num, 512))
        if got:
            cleaned = _strip_thinking(got.get("text", ""))
            if cleaned:
                return cleaned
    except Exception:  # noqa: BLE001
        pass

    base = cfg["base_url"].rstrip("/")
    payload = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": True,                      # 思考单独返回，不混进 content
        "options": {"temperature": 0.3, "num_predict": max(num, 512)},
    }
    try:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(base + "/api/chat", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=min(cfg.get("timeout", 120), 120)) as resp:
            data = json.loads(resp.read())
        answer = ((data.get("message") or {}).get("content") or "").strip()
        answer = _strip_thinking(answer)
        if answer:
            return answer
    except Exception:  # noqa: BLE001
        pass

    # 兜底：chat 不可用时退回 generate，并清理自述句
    try:
        body = json.dumps({
            "model": cfg["model"], "prompt": prompt, "stream": False,
            "think": False, "options": {"temperature": 0.3, "num_predict": num},
        }).encode()
        req = urllib.request.Request(base + "/api/generate", data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=min(cfg.get("timeout", 120), 120)) as resp:
            raw = json.loads(resp.read()).get("response", "")
        return _strip_thinking(raw) or None
    except Exception:  # noqa: BLE001
        return None


def _prose(text: str, limit: int = 400) -> str:
    """把 markdown 片段洗成能读的散文：去掉标题符号、表格、代码围栏与示意图。"""
    out = []
    for line in (text or "").splitlines():
        t = line.strip()
        if not t or t.startswith(("#", "|", ">", "*", "```")):
            continue
        if t.count("|") >= 1 or set(t) <= set("-| :"):
            continue
        if any(ch in t for ch in "│─→←┌└├"):
            continue
        t = re.sub(r"[`*]", "", t)
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) < 8:
            continue
        out.append(t)
        if sum(len(x) for x in out) >= limit:
            break
    joined = " ".join(out)
    if len(joined) < 8:
        raw = re.sub(r"[│─→←┌└├|`*#]", " ", text or "")
        raw = " ".join(l.strip() for l in raw.splitlines() if l.strip())
        joined = re.sub(r"\s+", " ", raw).strip()[:limit]
    parts = re.split(r"(?<=[。！？])", joined)
    return "".join(parts[:2])[:limit].strip()


def ai_suggest(ticket_id: str, actor: str) -> Dict[str, Any]:
    """教师侧：基于这条求助本身给处理建议。

    不引用站内文档——站内是“做这个系统”的调研材料，不是课程内容，
    拿它当教学依据会答非所问。
    """
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)

    course, topic, detail = t.get("course", ""), t.get("topic", ""), t.get("detail", "")
    asked = detail.rstrip("。. ")

    prompt = (
        "你在帮课程助教写回复学生的消息。只能根据下面这条求助里的信息写，不要编造课程内容。\n"
        "结构：第一段复述学生说的经过；第二段给 2-3 个学生自己能做的具体动作；"
        "第三段说明什么时候再联系、需要学生补什么。\n"
        "不要评分、不要下能力判断、不要承诺成绩。总字数 180 字以内。\n"
        f"课程：{course}\n问题：{topic}\n经过：{detail}\n只输出正文。"
    )
    answer = _llm(prompt, num=300)
    mode = "llm" if answer else "rule"

    if not answer:
        steps = [
            "先确认卡点：回一句问学生“是看不懂定义，还是不知道这类题怎么下手”，别急着讲。",
            f"给最小动作：让学生只做「{topic}」里最简单的一道，做完把过程拍照或打字发来。",
            "约定回复时间：告诉学生你会在他发来后 24 小时内回，避免他反复问。",
        ]
        answer = (
            f"我看了你的情况：{asked}。\n\n"
            + "\n".join(f"{i}. {x}" for i, x in enumerate(steps, 1))
            + "\n\n这条只根据学生描述写，具体知识点要你确认后再补。"
        )

    now = core.now()
    t["ai_draft"] = answer
    t["ai_used"] = True
    t["updated_at"] = now
    t.setdefault("history", []).append({"at": now, "by": actor, "action": "ai_suggest"})
    data[ticket_id] = t
    save(data)
    core.audit("ticket.ai_suggest", actor, "", {"id": ticket_id, "mode": mode})
    return {"draft": answer, "mode": mode, "evidence": [],
            "note": "依据仅来自这条求助，不含课程内容；知识点由老师补充。"}


def ai_answer(ticket_id: str, actor: str) -> Dict[str, Any]:
    """学生侧：先查课程内容库；没有课程内容就如实说明，不拿项目材料充数。"""
    started = time.time()
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)
    meta = core.load_users().get(actor, {})
    sid = str(meta.get("student_id", "")).strip() or actor
    if t.get("student_id") != sid:
        raise PermissionError("只能对自己的求助提问")

    course, topic, detail = t.get("course", ""), t.get("topic", ""), t.get("detail", "")
    query = " ".join(x for x in (course, topic) if x)
    hits = kb.search(query, 8, scope="course") if query else []

    # 用 2 字片段匹配：「极限定义」拆成 极限/限定/定义，避免整词对不上就判无关
    STOP = {"数学", "课程", "基础", "原理", "技术", "与数", "统计", "电子"}

    def _grams(text: str):
        clean = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
        return {clean[i:i + 2] for i in range(len(clean) - 1)} - STOP

    keys = _grams(topic) | {k for k in _grams(course) if len(k) == 2}

    def _scores(h):
        head = h.get("heading", "") or ""
        body = h.get("text") or ""
        return (sum(1 for k in keys if k in head), sum(1 for k in keys if k in body))

    # 先按标题命中挑，且必须有正文；标题段（只有标题没内容）跳过
    evidence = []
    fallback = None
    for h in hits:                      # 已按 BM25 排序
        body = _prose(h.get("text") or "")
        heading = h.get("heading", "") or ""
        if not body:
            continue
        # 文档标题段（正文短且标题像文档名）不作为证据
        if len(body) < 40 and ("讲义" in heading or "课程" in heading and len(heading) > 12):
            continue
        hs, bs = _scores(h)
        if hs > 0:
            evidence = [{"heading": h.get("heading", ""), "path": h.get("path", ""), "text": body}]
            break
        if fallback is None and bs >= 2:
            fallback = {"heading": h.get("heading", ""), "path": h.get("path", ""), "text": body}
    if not evidence and fallback:
        evidence = [fallback]

    if not evidence:
        # 没有可用课程内容：不给“看起来像答案”的东西
        answer = (
            "我这边还没有这门课的讲解资料，不能凭空给你讲，怕讲错反而误导你。\n"
            "你可以先做这三件事：\n"
            f"1. 回到「{topic}」对应的回放/讲义，找到你卡住的那一句，记下它前后的两句话；\n"
            "2. 用一句话写出你到底卡在哪：是看不懂符号、不知道怎么下手，还是算到一半断了；\n"
            "3. 把这两样发给助教，比只说「看不懂」更容易得到有效帮助。"
        )
        note = "未引用站内材料——站内是项目调研文档，不是课程内容。"
        core.audit("ticket.ai_answer", actor, "student", {"id": ticket_id, "mode": "guidance", "hits": 0})
        return {"answer": answer, "mode": "guidance", "evidence": [],
                "note": note}

    prompt = (
        f"材料：{'; '.join(e['text'] for e in evidence)[:900]}\n"
        f"学生问题：{topic}\n"
        '只输出一个 JSON：{"answer": "用材料里的内容直接回答，2 到 3 句话"}'
    )
    answer = _llm_json(prompt, num=320)
    mode = "llm" if answer else "rule"
    if not answer:
        first = evidence[0]["text"]
        head = evidence[0]["heading"] or "课程材料"
        answer = (
            f"我在《{head}》里找到这段，可能正好是你卡住的地方：\n{first}\n\n"
            f"看完还卡着的话，把「{topic}」具体写到哪一步断了告诉我（拍照或打字都行），我请助教跟进。"
        )
    elapsed_ms = int((time.time() - started) * 1000)
    core.audit("ticket.ai_answer", actor, "student",
               {"id": ticket_id, "mode": mode, "hits": len(evidence),
                "elapsed_ms": elapsed_ms, "tokens": _LAST_META.get("tokens", 0)})
    return {"answer": answer, "mode": mode, "evidence": evidence,
            "elapsed_ms": elapsed_ms,
            "note": "这是根据课程材料的自动回答，最终以助教回复为准。"}


def ai_followup(ticket_id: str, actor: str, question: str) -> Dict[str, Any]:
    """学生对同一条求助继续追问（D6）。仍只查课程内容。"""
    started = time.time()
    data = load()
    t = data.get(ticket_id)
    if not t:
        raise KeyError(ticket_id)
    meta = core.load_users().get(actor, {})
    sid = str(meta.get("student_id", "")).strip() or actor
    if t.get("student_id") != sid:
        raise PermissionError("只能对自己的求助提问")

    question = (question or "").strip()
    if len(question) < 4:
        raise ValueError("问题太短，多写几个字")

    hits = kb.search(f"{t.get('course','')} {question}", 8, scope="course")
    evidence = []
    for h in hits:
        body = _prose(h.get("text") or "")
        if body:
            evidence.append({"heading": h.get("heading", ""), "path": h.get("path", ""), "text": body})
            break

    if not evidence:
        answer = ("这个问题在课程资料里没找到相关内容，我不能编。\n"
                  "建议把老师讲这一段时的原话或题目拍照发给我，我再帮你对一下。")
        mode = "guidance"
    else:
        prompt = (f"材料：{evidence[0]['text'][:600]}\n学生追问：{question}\n"
                  '只输出一个 JSON：{"answer": "用材料内容直接回答，2 到 3 句话"}')
        answer = _llm_json(prompt)
        mode = "llm" if answer else "rule"
        if not answer:
            answer = f"材料里这一句可能有用：{evidence[0]['text'][:120]}\n还不对的话，把题目发我。"

    elapsed_ms = int((time.time() - started) * 1000)
    core.append_event("ticket.followup", {"id": ticket_id, "mode": mode}, actor)
    core.audit("ticket.ai_followup", actor, "student",
               {"id": ticket_id, "mode": mode, "elapsed_ms": elapsed_ms, "tokens": _LAST_META.get("tokens", 0)})
    return {"answer": answer, "mode": mode, "evidence": evidence,
            "elapsed_ms": elapsed_ms, "note": "自动回答，最终以助教回复为准。"}


def search(actor: str, role: str, q: str, limit: int = 20) -> Dict[str, Any]:
    """按关键词检索求助记录（学生看自己的，教师/复核看全部）。"""
    q = (q or "").strip()
    data = load()
    items = sorted(data.values(), key=lambda x: x.get("created_at", ""), reverse=True)
    if role == "student":
        meta = core.load_users().get(actor, {})
        sid = str(meta.get("student_id", "")).strip() or actor
        items = [t for t in items if t.get("student_id") == sid]
    if q:
        def hit(t):
            blob = " ".join(str(t.get(k, "")) for k in ("course", "topic", "detail", "reply", "student_id"))
            return q.lower() in blob.lower() or any(k in blob for k in q.split())
        items = [t for t in items if hit(t)]
    total = len(items)
    page = items[:limit]
    core.audit("ticket.search", actor, role, {"q": q, "hits": total})
    return {"query": q, "total": total, "count": len(page),
            "items": [_public(t, role != "student") for t in page]}
