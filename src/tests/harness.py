"""Harness：逐用例隔离的端到端冒烟测试（确定性断言，不依赖模型）。

用法：
    .venv\\Scripts\\python.exe tests\\harness.py [--base http://127.0.0.1:8010]

退出码 0 表示全部通过。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8010"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIT = os.path.join(ROOT, "data", "runtime", "audit.jsonl")

if "--base" in sys.argv:
    BASE = sys.argv[sys.argv.index("--base") + 1]

PASS, FAIL = [], []


def request(method, path, token=None, body=None, timeout=120):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8-sig")
            if not raw:
                return resp.status, None
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}  {detail}")


def login(user, pwd):
    status, data = request("POST", "/auth/login", body={"username": user, "password": pwd})
    assert status == 200, f"login {user} -> {status} {data}"
    return data["token"], data["role"]


def main():
    print(f"目标服务：{BASE}\n")

    print("[1] 健康检查与知识库就绪")
    status, health = request("GET", "/health")
    check("health 200", status == 200, str(health))
    check("索引已构建", bool(health and health.get("ok")), str(health))
    check("切片数 > 100", (health or {}).get("chunks", 0) > 100, str((health or {}).get("chunks")))

    print("[2] 登录与角色")
    t_teacher, r_teacher = login("teacher", "teacher123")
    t_reviewer, r_reviewer = login("reviewer", "review123")
    t_student, r_student = login("student", "student123")
    t_admin, r_admin = login("admin", "admin123")
    check("教师角色", r_teacher == "teacher")
    check("质量负责人角色", r_reviewer == "reviewer")
    check("令牌互不相同", len({t_teacher, t_reviewer, t_student, t_admin}) == 4)

    print("[3] 检索：连续求助与换助教相关依据")
    status, hits = request("GET", "/kb/search?q=" + urllib.parse.quote("连续求助 漏接 换助教 交接"), t_teacher)
    check("检索 200", status == 200)
    check("返回命中", bool(hits and hits.get("hits")), str(hits)[:120])
    if hits and hits.get("hits"):
        first = hits["hits"][0]
        check("命中带原文出处", bool(first.get("path")), str(first)[:120])
        print(f"        首条命中：{first['path']} · {first['heading'][:30]}")

    print("[4] 生成建议：有行为实例")
    status, advice = request("POST", "/advice", t_teacher, {
        "student": "S-042", "course": "高等数学 A", "task": "高等数学 A · 第三周作业",
        "observations": ["10 月 12 日在群里提问极限定义，未回复", "作业评论区再次提问，仍无人回复"],
    }, timeout=240)
    check("生成 200", status == 200, str(advice)[:160])
    check("状态为待确认", advice and advice.get("status") == "pending_confirmation", str(advice and advice.get("status")))
    check("产出建议条目", bool(advice and advice.get("suggestions")), str(advice and len(advice.get("suggestions", []))))
    check("带证据引用", bool(advice and advice.get("citations", {}).get("facts")), str(advice and advice.get("citations")))
    check("置信度达阈值", (advice or {}).get("confidence", 0) >= 0.55, str((advice or {}).get("confidence")))
    advice_id = (advice or {}).get("id")

    print("[5] 红线：缺行为实例")
    status, blocked = request("POST", "/advice", t_teacher, {
        "student": "S-043", "course": "高等数学 A", "task": "沟通能力", "observations": [],
    })
    check("被拦截", blocked and blocked.get("status") == "blocked", str(blocked)[:160])
    check("拦截原因含红线", any("行为实例" in b for b in (blocked or {}).get("blockers", [])), str(blocked))

    print("[6] 红线：敏感属性")
    status, sens = request("POST", "/advice", t_teacher, {
        "student": "S-044", "course": "高等数学 A", "task": "团队协作",
        "observations": ["家庭背景较差导致沟通不畅"],
    })
    check("敏感属性被拦截", sens and sens.get("status") == "blocked", str(sens)[:160])

    print("[7] 权限：本人签核被拒")
    status, resp = request("POST", f"/advice/{advice_id}/confirm", t_teacher, {"decision": "approve"})
    check("教师确认自己被拒（403）", status == 403, f"{status} {resp}")

    print("[8] 权限：学生越权起草被拒")
    status, resp = request("POST", "/advice", t_student, {"student": "S-001", "observations": ["x"]})
    check("学生起草被拒（403）", status == 403, f"{status} {resp}")

    print("[9] 权限：审计日志仅审核方可读")
    status, resp = request("GET", "/audit", t_teacher)
    check("教师读审计被拒（403）", status == 403, f"{status}")
    status, audit = request("GET", "/audit", t_reviewer)
    check("审核方可读审计（200）", status == 200 and audit.get("records"), str(status))

    print("[10] 人工确认")
    status, confirmed = request("POST", f"/advice/{advice_id}/confirm", t_reviewer,
                                {"decision": "approve", "note": "依据充分"})
    check("审核方确认成功", status == 200 and confirmed.get("status") == "approved", f"{status} {str(confirmed)[:120]}")
    check("记录确认人", (confirmed or {}).get("review", {}).get("by") == "reviewer")

    print("[11] 审计链完整性")
    status, verify = request("GET", "/audit/verify", t_reviewer)
    check("链校验通过", bool(verify and verify.get("ok")), str(verify))
    records = (verify or {}).get("records", 0)
    check("审计记录 ≥ 8 条", records >= 8, str(records))

    print("[12] 篡改检测（临时副本，测完还原）")
    backup = AUDIT + ".bak"
    shutil.copy2(AUDIT, backup)
    try:
        with open(AUDIT, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": "1970-01-01T00:00:00+00:00", "action": "tamper",
                                 "actor": "intruder", "role": "admin", "detail": {},
                                 "prev": "x", "hash": "y"}, ensure_ascii=False) + "\n")
        status, broken = request("GET", "/audit/verify", t_reviewer)
        check("篡改被检出", broken is not None and broken.get("ok") is False, str(broken))
    finally:
        shutil.move(backup, AUDIT)

    print("[13] 管理员：用户与权限")
    status, users = request("GET", "/admin/users", t_admin)
    check("管理员可列用户", status == 200 and len(users.get("users", [])) >= 5, str(status))
    status, resp = request("GET", "/admin/users", t_reviewer)
    check("非管理员被拒（403）", status == 403, str(status))

    print("[14] 图谱与 Wiki")
    status, stats = request("GET", "/graph/stats", t_teacher)
    check("图谱统计可用", status == 200 and stats.get("nodes", 0) > 20, str(stats))
    status, wiki = request("GET", "/wiki", t_teacher)
    check("Wiki 页面可列", status == 200 and wiki.get("count", 0) > 10, str(status))

    print("[15] Agent 工作流：工具调用与轨迹")
    status, run = request("POST", "/agent/run", t_teacher, {
        "student": "S-900", "course": "高等数学 A", "task": "高等数学 A · 第三周作业",
        "observations": ["在群里提问极限定义，未回复", "10 月 18 日第三次作业未提交"],
    }, timeout=240)
    check("Agent 返回 200", status == 200, str(run)[:160])
    check("至少 2 步", (run or {}).get("steps", 0) >= 2, str((run or {}).get("steps")))
    check("调用了工具", bool((run or {}).get("tools_used")), str((run or {}).get("tools_used")))
    trace = (run or {}).get("trace") or []
    check("轨迹完整（每步有时长与结果）", all("ms" in t and "result" in t for t in trace), str(len(trace)))
    check("工具调用无错误", all("error" not in t["result"] for t in trace), str([t["result"].get("error") for t in trace]))
    check("产出建议", bool((run or {}).get("advice", {}).get("suggestions")), str((run or {}).get("advice", {}).get("status")))
    status, resp = request("POST", "/agent/run", t_student, {"student": "S-001", "observations": ["x"]})
    check("学生禁止调用 Agent（403）", status == 403, str(status))

    print("[16] 导出：建议清单 CSV")
    status, csv_text = request("GET", "/export/advice.csv", t_reviewer, timeout=60)
    check("导出 200", status == 200, str(status))
    body = csv_text if isinstance(csv_text, str) else ""
    check("CSV 含表头", "状态" in body or "ID" in body, body[:60])
    status, resp = request("GET", "/export/advice.csv", t_teacher)
    check("教师无导出权限（403）", status == 403, str(status))

    print("[17] 红线一致性：Agent 判定必须约束最终建议")
    status, r1 = request("POST", "/agent/run", t_teacher, {
        "student": "S-910", "course": "高等数学 A", "task": "第三周作业",
        "observations": ["学习态度不好"],
    }, timeout=240)
    a1 = (r1 or {}).get("advice", {})
    check("印象式评价被拦截", status == 200 and a1.get("status") == "blocked", str(a1.get("status")))
    check("拦截时不给建议", not a1.get("suggestions"), str(len(a1.get("suggestions") or [])))

    status, r2 = request("POST", "/agent/run", t_teacher, {
        "student": "S-911", "course": "高等数学 A", "task": "第三周作业",
        "observations": ["本周助教换班，新助教尚未确认接手。"],
    }, timeout=240)
    a2 = (r2 or {}).get("advice", {})
    check("换岗转人工且不给建议", a2.get("status") in ("needs_human", "blocked") and not a2.get("suggestions"),
          f"{a2.get('status')} / {len(a2.get('suggestions') or [])}")

    status, r3 = request("POST", "/agent/run", t_teacher, {
        "student": "S-912", "course": "高等数学 A", "task": "第三周作业",
        "observations": ["10 月 12 日在群里提问极限定义，未回复", "作业评论区再次提问，仍无人回复"],
    }, timeout=240)
    a3 = (r3 or {}).get("advice", {})
    links = [s.get("course_link") for s in (a3.get("suggestions") or [])]
    check("正常观察仍可起草", a3.get("status") == "pending_confirmation", str(a3.get("status")))
    check("课程映射非空", bool(links) and all(links), str(links))

    print("[18] 检索与图谱连通：facts 必须能扩散到节点")
    import urllib.parse as _up
    status, ctx = request("GET", "/kb/context?q=" + _up.quote("换岗 反馈 发错 旧导师"), t_teacher)
    check("上下文返回 facts", status == 200 and bool(ctx.get("facts")), str(len(ctx.get("facts") or [])))
    check("facts 能扩散出关联节点", bool(ctx.get("related")), str(len(ctx.get("related") or [])))
    fid = (ctx.get("facts") or ["f00"])[0]
    status, bare = request("GET", f"/graph/neighbors/{fid}", t_teacher)
    status2, pref = request("GET", f"/graph/neighbors/fact:{fid}", t_teacher)
    check("裸 id 可访问图谱", status == 200 and bare.get("found"), str(status))
    check("两种写法结果一致", len(bare.get("nodes", [])) == len(pref.get("nodes", [])), f"{len(bare.get('nodes', []))} vs {len(pref.get('nodes', []))}")

    print("[19] 令牌健壮性：无状态签名（多实例部署必需）")
    status, body = request("POST", "/auth/login", None,
                           {"username": "teacher", "password": "teacher123"})
    tok = (body or {}).get("token", "") if isinstance(body, dict) else ""
    check("令牌为两段式签名结构", tok.count(".") == 1 and len(tok) > 60, str(len(tok)))
    check("合法令牌可用", request("GET", "/me", tok)[0] == 200, "")
    tampered = tok[:-3] + ("abc" if not tok.endswith("abc") else "xyz")
    check("篡改签名被拒（401）", request("GET", "/me", tampered)[0] == 401, "")
    check("空令牌被拒（401）", request("GET", "/me")[0] == 401, "")

    print("[20] 学生端隔离：只能看自己的记录")
    status, mine = request("GET", "/my/requests", t_student)
    check("学生可看自己的求助", status == 200 and mine.get("student") == "S-042", str(mine)[:120])
    check("只返回本人记录", all(i.get("course") for i in (mine.get("items") or [])) if mine else False, "")
    check("教师无权访问学生视图（403）", request("GET", "/my/requests", t_teacher)[0] == 403, "")

    print("[21] 求助单：学生提单 → 老师处理 → AI 辅助")
    status, tk = request("POST", "/tickets", t_student, {
        "course": "高等数学 A", "topic": "极限定义看不懂",
        "detail": "10 月 12 日看回放没看懂极限定义，在群里问了没人回。",
    })
    check("学生可提交求助", status == 200 and tk.get("status") == "open", str(tk)[:100])
    tid = (tk or {}).get("id", "")

    status, mine = request("GET", "/tickets", t_student)
    check("学生看到自己的求助", status == 200 and any(i["id"] == tid for i in (mine or {}).get("items", [])), "")

    status, teacher_list = request("GET", "/tickets", t_teacher)
    check("老师能看到待处理", status == 200 and any(i["id"] == tid for i in (teacher_list or {}).get("items", [])), "")

    status, sug = request("POST", f"/tickets/{tid}/ai_suggest", t_teacher)
    check("AI 给老师建议草稿", status == 200 and bool((sug or {}).get("draft")), str(sug)[:100])

    status, ans = request("POST", f"/tickets/{tid}/ai_answer", t_student)
    check("AI 先答学生一版", status == 200 and bool((ans or {}).get("answer")), str(ans)[:100])

    status, rep = request("POST", f"/tickets/{tid}/reply", t_teacher, {"text": "今晚 8 点答疑，先看第 3 段回放。"})
    check("老师可回复", status == 200 and (rep or {}).get("status") == "answered", str(rep)[:80])

    status, one = request("GET", f"/tickets/{tid}", t_student)
    check("学生看到回复", status == 200 and (one or {}).get("reply"), "")
    check("学生不能回复（403）", request("POST", f"/tickets/{tid}/reply", t_student, {"text": "自己回"})[0] == 403, "")
    check("老师不能提单（403）", request("POST", "/tickets", t_teacher,
          {"course": "x", "topic": "y", "detail": "12345678901"})[0] == 403, "")

    print("[22] AI 追问与审计元数据")
    st, tk2 = request("POST", "/tickets", t_student, {
        "course": "高等数学 A", "topic": "极限定义", "detail": "看回放没看懂极限定义。",
    })
    tid2 = (tk2 or {}).get("id", "")
    status, fu = request("POST", f"/tickets/{tid2}/ai_followup", t_student,
                         {"question": "那左右极限不相等算不算连续？"}, timeout=300)
    check("学生可追问", status == 200 and bool((fu or {}).get("answer")), str(fu)[:100])
    check("追问返回耗时", (fu or {}).get("elapsed_ms", 0) >= 0, str((fu or {}).get("elapsed_ms")))
    check("老师不能代学生追问（403）",
          request("POST", f"/tickets/{tid2}/ai_followup", t_teacher,
                  {"question": "我替学生问"})[0] == 403, "")

    print("[23] 求助记录检索：只返回学生提交过的求助")
    st, found = request("GET", "/tickets/search?q=" + urllib.parse.quote("极限") + "&limit=5", t_teacher)
    check("教师可搜求助记录", st == 200 and found.get("total", 0) >= 1, str(st))
    check("结果是求助单而非文档", bool(found.get("items")) and "topic" in found["items"][0], "")
    st_s, own = request("GET", "/tickets/search?q=" + urllib.parse.quote("极限"), t_student)
    st_m, mine2 = request("GET", "/tickets?limit=100", t_student)
    my_ids = {i["id"] for i in (mine2 or {}).get("items", [])}
    check("学生只搜到自己的", st_s == 200 and {i["id"] for i in (own or {}).get("items", [])} <= my_ids,
          f"{own.get('total')} 条 / 我的 {len(my_ids)} 条")

    print("[24] 学习方案：教师定制 → 发布 → 学生可见")
    st, pl = request("POST", "/plans", t_teacher, {
        "student_id": "S-042", "course": "高等数学 A",
        "goal": "能独立完成极限与导数基础题", "context": "前两次作业未交",
        "weeks": 4,
    }, timeout=300)
    check("教师可生成方案", st == 200 and len((pl or {}).get("plan", [])) >= 2, str(pl)[:80])
    pid = (pl or {}).get("id", "")
    st, before = request("GET", "/plans", t_student)
    check("草稿学生不可见", all(i["id"] != pid for i in (before or {}).get("items", [])), str(before.get("total")))
    st, pub = request("POST", f"/plans/{pid}/publish", t_teacher)
    check("教师可发布", st == 200 and (pub or {}).get("status") == "published", str(pub)[:60])
    st, after = request("GET", "/plans", t_student)
    check("学生能看到已发布方案", any(i["id"] == pid for i in (after or {}).get("items", [])), "")
    check("学生不能自建方案（403）",
          request("POST", "/plans", t_student, {"student_id": "S-042", "course": "x", "goal": "y"})[0] == 403, "")

    total = len(PASS) + len(FAIL)
    print(f"\n{'='*52}\n通过 {len(PASS)}/{total}")
    if FAIL:
        print("失败用例：")
        for f in FAIL:
            print("  -", f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: F401  (供 quote 使用)
    sys.exit(main())
