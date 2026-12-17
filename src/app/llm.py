"""可选 LiteLLM 适配层。

原则：
- 只在 config.json 的 llm.framework = auto|litellm 且环境里装了 litellm 时才启用；
- 任何异常（未安装、超时、返回不合法）都返回 None，由调用方回退到原有 urllib 调用；
- 原有配置项（enabled/base_url/model/timeout）全部沿用，不改调用方参数语义。

可强制关闭：环境变量 LSM_LLM_FRAMEWORK=urllib。
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

from . import core


def _cfg() -> Dict[str, Any]:
    return core.CONFIG.get("llm", {}) or {}


def framework_mode() -> str:
    env = os.environ.get("LSM_LLM_FRAMEWORK", "").strip().lower()
    if env:
        return env
    return str(_cfg().get("framework", "auto")).strip().lower() or "auto"


def litellm_available() -> bool:
    if framework_mode() == "urllib":
        return False
    try:
        import litellm  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _model_name() -> str:
    model = str(_cfg().get("model") or "qwen3:4b")
    if "/" in model:
        return model
    return "ollama_chat/" + model


def complete(prompt: str, num: int = 300, json_mode: bool = False) -> Optional[Dict[str, Any]]:
    """调用本地模型；成功返回 {text, tokens, elapsed_ms, model}，失败返回 None。"""
    if not _cfg().get("enabled") or not litellm_available():
        return None
    try:
        import litellm
        try:
            litellm.suppress_debug_info = True
        except Exception:  # noqa: BLE001
            pass
        kwargs: Dict[str, Any] = {
            "model": _model_name(),
            "messages": [{"role": "user", "content": prompt}],
            "api_base": _cfg().get("base_url"),
            "temperature": 0.2,
            "max_tokens": max(int(num), 256),
            "timeout": min(int(_cfg().get("timeout", 120)), 120),
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        started = time.time()
        resp = litellm.completion(**kwargs)
        text = (resp.choices[0].message.content or "").strip()
        usage = getattr(resp, "usage", None)
        tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        return {
            "text": text,
            "tokens": tokens,
            "elapsed_ms": int((time.time() - started) * 1000),
            "model": _cfg().get("model"),
            "framework": "litellm",
        }
    except Exception:  # noqa: BLE001
        return None
