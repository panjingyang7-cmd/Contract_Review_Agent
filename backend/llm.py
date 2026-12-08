import json
import re
import httpx
from time import perf_counter
from .config import settings
from .telemetry import add_call


def ask_json(system: str, user: str) -> dict:
    cfg = settings()
    if not cfg.model_api_key:
        raise RuntimeError("未配置 MODEL_API_KEY")
    started, usage, error = perf_counter(), None, None
    try:
        with httpx.Client(timeout=120) as client:
            response = client.post(
                cfg.model_base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {cfg.model_api_key}"},
                json={"model": cfg.model_name, "temperature": 0,
                      "response_format": {"type": "json_object"},
                      "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
            )
            response.raise_for_status()
        result = response.json()
        usage = result.get("usage")
        raw = result["choices"][0]["message"]["content"]
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("模型未返回 JSON 对象")
        return value
    except Exception as exc:
        error = type(exc).__name__
        raise
    finally:
        add_call(cfg.model_name, (perf_counter()-started)*1000, "failed" if error else "completed", usage, error)
