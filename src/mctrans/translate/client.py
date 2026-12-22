from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

from ..config import ProviderConfig


class LLMClient(Protocol):
    model: str

    def complete(self, system: str, user: str) -> str: ...


@dataclass
class Usage:
    """接口返回的实际用量（多线程累加）。"""

    requests: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    def cost(self, price_input: float, price_output: float) -> float:
        return self.input_tokens / 1e6 * price_input + self.output_tokens / 1e6 * price_output


def _num(obj, name: str) -> int:
    value = getattr(obj, name, None) if obj is not None else None
    return value if isinstance(value, int) else 0


class OpenAICompatClient:
    """OpenAI 兼容接口客户端。429/5xx/超时由 openai SDK 自动指数退避重试。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 90.0,
                 max_retries: int = 2, temperature: float = 0.2, extra_body: dict | None = None):
        _patch_windows_socket_readable()
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.temperature = temperature
        self.extra_body = extra_body
        self.usage = Usage()
        self._lock = threading.Lock()
        # 每条工作线程独立持有客户端与连接池，避免 Windows 下多线程争抢共享连接池触发 WinError 10038
        self._local = threading.local()

    def _new_client(self):
        import openai
        from openai import OpenAI

        # 超时不宜过长：引擎自己会把失败的条目拆小重试，单个请求挂住不应拖住整个任务
        # 使用 openai.Timeout 兼容 openai 1.x~3.x（3.x 底层已切换到 httpx2）
        return OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            max_retries=self.max_retries,
            timeout=openai.Timeout(self.timeout, connect=15.0),
        )

    def _get_client(self):
        client = getattr(self._local, "client", None)
        if client is None:
            client = self._new_client()
            self._local.client = client
        return client

    def _reset_thread_client(self) -> None:
        client = getattr(self._local, "client", None)
        self._local.client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _request_once(self, system: str, user: str):
        return self._get_client().chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=self.temperature,
            response_format={"type": "json_object"},
            extra_body=self.extra_body,
        )

    def complete(self, system: str, user: str) -> str:
        from openai import APIConnectionError

        try:
            resp = self._request_once(system, user)
        except OSError:
            # 底层 socket 失效（如 Windows WSAENOTSOCK / WinError 10038）：重建当前线程客户端后立即重发一次
            self._reset_thread_client()
            resp = self._request_once(system, user)
        except APIConnectionError:
            # 连接异常后清理当前线程的旧连接池，避免后续重试继续复用异常连接
            self._reset_thread_client()
            raise
        u = getattr(resp, "usage", None)
        if u is not None:
            with self._lock:
                self.usage.requests += 1
                self.usage.input_tokens += _num(u, "prompt_tokens")
                self.usage.output_tokens += _num(u, "completion_tokens")
                self.usage.cached_tokens += _num(getattr(u, "prompt_tokens_details", None), "cached_tokens")
                self.usage.reasoning_tokens += _num(getattr(u, "completion_tokens_details", None), "reasoning_tokens")
        content = resp.choices[0].message.content
        if not content:
            raise RuntimeError("模型返回了空内容")
        return content


def _patch_windows_socket_readable() -> None:
    """修复 httpcore/httpcore2 在 Windows 上 select.select 检查失效 socket 时抛出 WinError 10038、
    导致坏连接滞留连接池并让后续所有请求雪崩失败的问题。"""
    for pkg in ("httpcore2", "httpcore"):
        try:
            utils = __import__(f"{pkg}._utils", fromlist=["is_socket_readable"])
        except Exception:
            continue
        orig = getattr(utils, "is_socket_readable", None)
        if orig is None:
            continue
        if getattr(orig, "_mctrans_patched", False):
            safe = orig
        else:
            def _make_safe(fn):
                def _safe_is_socket_readable(sock) -> bool:
                    try:
                        return fn(sock)
                    except (OSError, ValueError):
                        return True  # 视为已断开，让连接池正常移除该连接

                _safe_is_socket_readable._mctrans_patched = True
                return _safe_is_socket_readable

            safe = _make_safe(orig)
            utils.is_socket_readable = safe
        for sub in ("_backends.sync", "_backends.anyio"):
            try:
                mod = __import__(f"{pkg}.{sub}", fromlist=["is_socket_readable"])
            except Exception:
                continue
            if hasattr(mod, "is_socket_readable"):
                mod.is_socket_readable = safe


def client_from_config(p: ProviderConfig) -> OpenAICompatClient:
    # 只对明确支持的接口发送 enable_thinking，避免其他服务因未知参数报错
    extra = {"enable_thinking": p.enable_thinking} if p.supports_thinking_switch() else None
    return OpenAICompatClient(base_url=p.base_url, api_key=p.resolve_api_key(), model=p.model, extra_body=extra)
