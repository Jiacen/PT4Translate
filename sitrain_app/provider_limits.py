"""Local request/token admission shared by all files using one provider."""
from __future__ import annotations

from collections import deque
import hashlib
import json
import math
import threading
import time


class RequestCancelled(RuntimeError):
    pass


class ProviderLimiter:
    def __init__(self, rpm: int, tpm: int, *, clock=None, sleep=None):
        self.rpm, self.tpm = rpm, tpm
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep
        self.interval = 60.0 / rpm if rpm > 0 else 0.0
        self.next_start = self.cooldown_until = 0.0
        self.entries = deque()
        self.lock = threading.Lock()
        self.last_entry = None

    def pause(self, seconds: float):
        with self.lock:
            self.cooldown_until = max(self.cooldown_until, self.clock() + seconds)

    def wait(self, tokens: int, *, on_wait=None, cancelled=None, deadline=None):
        if self.tpm and tokens > self.tpm:
            raise ValueError("单条文本及翻译上下文超过当前每分钟 Token 预算，请在管理设置中核对预算，或减少过大的术语/翻译记忆上下文")
        last_notice = float('-inf')
        while True:
            if cancelled is not None and cancelled.is_set():
                raise RequestCancelled("本文件的翻译请求已停止")
            with self.lock:
                now = self.clock()
                while self.entries and self.entries[0][0] <= now - 60:
                    self.entries.popleft()
                ready = max(self.next_start, self.cooldown_until)
                if self.tpm:
                    total = sum(entry[1] for entry in self.entries)
                    for entry in self.entries:
                        if total + tokens <= self.tpm:
                            break
                        ready = max(ready, entry[0] + 60)
                        total -= entry[1]
                delay = ready - now
                if deadline is not None and ready > deadline:
                    raise ValueError('接口要求的等待时间超过本轮自动重试上限，已保留任务；请稍后重试失败文件')
                if delay <= .001:
                    receipt = [now, tokens]
                    self.entries.append(receipt)
                    self.last_entry = receipt
                    self.next_start = now + max(self.interval, 60.0 * tokens / self.tpm if self.tpm else 0)
                    return receipt
            if on_wait and delay >= 1 and now - last_notice >= 5:
                on_wait(f"正在按接口额度排队，约 {math.ceil(delay)} 秒后继续")
                last_notice = now
            self.sleep(min(max(.001, delay), 1.0))

    def settle(self, receipt, actual_tokens):
        if not isinstance(actual_tokens, int) or isinstance(actual_tokens, bool) or actual_tokens <= 0:
            return
        with self.lock:
            receipt[1] = actual_tokens
            if self.last_entry is receipt:
                self.next_start = receipt[0] + max(self.interval, 60.0 * actual_tokens / self.tpm if self.tpm else 0)


_limiters = {}
_lock = threading.Lock()


def shared_limiter(config: dict) -> ProviderLimiter:
    settings = config.get('config') or {}
    rpm, tpm = max(0, int(settings.get('rpm', 60))), max(0, int(settings.get('tpm', 18000)))
    # One process-wide budget for the same endpoint/model, even if configured
    # under more than one display name. No credential is stored in this key.
    key = (config.get('base_url', ''), config.get('model', ''), rpm, tpm)
    with _lock:
        if key not in _limiters:
            _limiters[key] = ProviderLimiter(rpm, tpm)
        return _limiters[key]


def token_count(text: str) -> int:
    try:
        from core.engine.calculation_tokens import get_encoder
        return len(get_encoder().encode(text, disallowed_special=()))
    except (ImportError, OSError, RuntimeError):
        # Offline fallback; UTF-8 bytes conservatively bound the common BPE
        # tokenizers. This changes speed, never document contents.
        return len(text.encode('utf-8'))


def estimate_request(payload: dict) -> int:
    prompt = {key: payload[key] for key in ('messages', 'translation_options') if key in payload}
    input_tokens = math.ceil(token_count(json.dumps(prompt, ensure_ascii=False)) * 1.25) + 32
    return input_tokens + int(payload.get('max_tokens') or 512)


def request_cache_key(config: dict, payload: dict) -> str:
    # Only complete responses enter the cache. A later length-budget change
    # should not discard an already complete translation of the same request.
    body = {key: value for key, value in payload.items() if key != 'max_tokens'}
    value = (config.get('base_url'), config.get('model'), body)
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
