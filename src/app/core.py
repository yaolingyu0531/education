"""核心：配置、口令、令牌、权限、事件存储、审计链。"""
from __future__ import annotations

import hashlib
import hmac
import json
import base64
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_config() -> Dict[str, Any]:
    path = os.path.join(BASE, "config.json")
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


CONFIG = load_config()


def path_of(key: str) -> str:
    raw = CONFIG["paths"][key]
    return raw if os.path.isabs(raw) else os.path.join(BASE, raw)


def ensure_dirs() -> None:
    for key in ("docs", "runtime"):
        os.makedirs(path_of(key), exist_ok=True)


# --------------------------------------------------------------------- 口令
def hash_password(password: str, salt: str | None = None) -> Dict[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000)
    return {"salt": salt, "hash": digest.hex(), "algo": "pbkdf2-sha256-120k"}


def verify_password(password: str, record: Dict[str, str]) -> bool:
    calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(record["salt"]), 120_000)
    return hmac.compare_digest(calc.hex(), record["hash"])


# --------------------------------------------------------------------- 用户
def users_path() -> str:
    return os.path.join(path_of("runtime"), "users.json")


def load_users() -> Dict[str, Dict[str, Any]]:
    path = users_path()
    seed = {
        "admin": {"role": "admin", "name": "系统管理员", "password": "admin123"},
        "coordinator": {"role": "coordinator", "name": "学习服务主任（顾明岚）", "password": "coord123"},
        "teacher": {"role": "teacher", "name": "助教（林亦舟）", "password": "teacher123"},
        "reviewer": {"role": "reviewer", "name": "教学负责人（唐映秋）", "password": "review123"},
        "student": {"role": "student", "name": "学生（演示）", "password": "student123", "student_id": "S-042"},
    }

    if not os.path.exists(path):
        data: Dict[str, Dict[str, Any]] = {}
        for user, meta in seed.items():
            data[user] = {
                "role": meta["role"],
                "name": meta.get("name", ""),
                "student_id": meta.get("student_id", ""),
                "credential": hash_password(meta["password"]),
                "created_at": now(),
            }
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    # 迁移：老文件缺 name / student_id，按种子补齐（不动口令）
    changed = False
    for user, meta in seed.items():
        if user in data:
            for field in ("name", "student_id"):
                if meta.get(field) and data[user].get(field) != meta[field]:
                    data[user][field] = meta[field]
                    changed = True
    if changed:
        save_users(data)
    return data


def save_users(users: Dict[str, Dict[str, Any]]) -> None:
    with open(users_path(), "w", encoding="utf-8") as fh:
        json.dump(users, fh, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------- 令牌（无状态签名）
# 评审发现：原实现把会话放在进程内存 SESSIONS 里，单机可用，但部署到多实例/无状态平台后，
# 登录请求与后续请求落在不同进程，令牌查不到 → 全部 401。
# 改为 HMAC 签名令牌：任何实例用同一密钥即可独立校验，不依赖共享存储。

_SECRET_CACHE: Optional[bytes] = None


def _token_secret() -> bytes:
    """密钥来源优先级：环境变量 → 运行时文件 → 由配置内容确定性派生。

    第三种是给只读文件系统的平台兜底：同一份代码/配置算出的密钥相同，
    多实例之间可以互相验签。生产环境应显式设置 LSM_TOKEN_SECRET。
    """
    global _SECRET_CACHE
    if _SECRET_CACHE is not None:
        return _SECRET_CACHE

    env = os.environ.get("LSM_TOKEN_SECRET")
    if env:
        _SECRET_CACHE = hashlib.sha256(env.encode("utf-8")).digest()
        return _SECRET_CACHE

    path = os.path.join(path_of("runtime"), "token_secret.txt")
    try:
        if os.path.exists(path):
            with open(path, "rb") as fh:
                _SECRET_CACHE = fh.read()
                return _SECRET_CACHE
        value = secrets.token_hex(32)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(value)
        _SECRET_CACHE = value.encode("utf-8")
        return _SECRET_CACHE
    except OSError:
        payload = json.dumps(CONFIG, sort_keys=True, ensure_ascii=False).encode("utf-8")
        _SECRET_CACHE = hashlib.sha256(payload + b"|lsm-token-v1").digest()
        return _SECRET_CACHE


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def issue_token(username: str, role: str, ttl: int = 8 * 3600) -> str:
    payload = json.dumps({"u": username, "r": role, "exp": int(time.time()) + ttl},
                         separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = _b64(payload)
    sig = _b64(hmac.new(_token_secret(), body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + sig


def resolve_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token or token.count(".") != 1:
        return None
    body, sig = token.split(".", 1)
    expect = _b64(hmac.new(_token_secret(), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        data = json.loads(_unb64(body).decode("utf-8"))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    return {"user": data.get("u"), "role": data.get("r"), "exp": data.get("exp")}


# --------------------------------------------------------------------- 权限
def can(role: str, action: str) -> bool:
    """默认拒绝；命中 deny 立即拒绝；再查 allow。"""
    matrix = CONFIG["rbac"]
    if action in matrix.get("deny", {}).get(role, []):
        return False
    return action in matrix.get("allow", {}).get(role, [])


def permissions_of(role: str) -> List[str]:
    return sorted(CONFIG["rbac"].get("allow", {}).get(role, []))


# --------------------------------------------------------------------- 事件
def events_path() -> str:
    return os.path.join(path_of("runtime"), "events.jsonl")


def append_event(kind: str, payload: Dict[str, Any], actor: str = "system") -> Dict[str, Any]:
    event = {
        "id": "evt_" + uuid.uuid4().hex[:12],
        "at": now(),
        "kind": kind,
        "actor": actor,
        "payload": payload,
    }
    ensure_dirs()
    with open(events_path(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def read_events(limit: int = 200) -> List[Dict[str, Any]]:
    path = events_path()
    if not os.path.exists(path):
        return []
    out: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out[-limit:][::-1]


# --------------------------------------------------------------------- 审计
def audit_path() -> str:
    return os.path.join(path_of("runtime"), "audit.jsonl")


def _canonical(record: Dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


AUDIT_LOCK = threading.Lock()


def audit(action: str, actor: str, role: str, detail: Dict[str, Any]) -> Dict[str, Any]:
    """追加一条审计记录。全程加锁：读末条哈希与写入必须原子，
    否则并发请求会拿到同一个 prev，导致链分叉。"""
    with AUDIT_LOCK:
        ensure_dirs()
        prev = ""
        path = audit_path()
        if os.path.exists(path):
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 4096))
                tail = fh.read().decode("utf-8", "ignore").strip().splitlines()
                if tail:
                    try:
                        prev = json.loads(tail[-1]).get("hash", "")
                    except json.JSONDecodeError:
                        prev = ""
        record = {
            "at": now(),
            "action": action,
            "actor": actor,
            "role": role,
            "detail": detail,
            "prev": prev,
        }
        record["hash"] = hashlib.sha256((prev + _canonical(record)).encode()).hexdigest()
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record


def read_audit(limit: int = 200) -> List[Dict[str, Any]]:
    path = audit_path()
    if not os.path.exists(path):
        return []
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows[-limit:][::-1]


def verify_audit() -> Dict[str, Any]:
    with AUDIT_LOCK:
        rows = list(reversed(read_audit(limit=100000)))
    prev = ""
    for idx, row in enumerate(rows):
        if row.get("prev", "") != prev:
            return {"ok": False, "broken_at": idx, "reason": "prev 指针不连续", "records": len(rows)}
        expect = hashlib.sha256((prev + _canonical(row)).encode()).hexdigest()
        if expect != row.get("hash"):
            return {"ok": False, "broken_at": idx, "reason": "记录内容被改动", "records": len(rows)}
        prev = row["hash"]
    return {"ok": True, "records": len(rows)}


# --------------------------------------------------------------------- 脱敏
import re

PHONE = re.compile(r"\b1[3-9]\d{9}\b")
IDCARD = re.compile(r"\b\d{17}[\dxX]\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
NAME_HINT = re.compile(r"(同学|学生)[:：]?\s*[\u4e00-\u9fa5]{2,4}")


def mask(text: str) -> str:
    text = PHONE.sub("[手机号]", text)
    text = IDCARD.sub("[证件号]", text)
    text = EMAIL.sub("[邮箱]", text)
    return text
