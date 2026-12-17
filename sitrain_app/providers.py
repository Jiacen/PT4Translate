from __future__ import annotations

import json
import os
import random
import re
import time
import threading
import math
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from typing import Callable

import requests

from .ppt_fidelity import restore_soft_breaks
from .provider_limits import RequestCancelled, estimate_request, request_cache_key, shared_limiter, token_count


@dataclass
class TranslationRequest:
    units: list[tuple[str, str]]
    source_lang: str
    target_lang: str
    terms: list[dict]
    memory: list[dict]
    preserve_line_breaks: bool = False
    line_groups: dict[str, list[int]] | None = None
    cache_file_id: str | None = None
    on_wait: Callable[[str], None] | None = None


class ProviderError(RuntimeError):
    pass


def _key(config: dict) -> str:
    env_name = config.get("config", {}).get("api_key_env")
    return os.getenv(env_name, "") if env_name else config.get("api_key", "")


class _HTTPProviderError(ProviderError):
    def __init__(self, message, *, retryable=False, rate_limited=False, retry_after=0):
        super().__init__(message)
        self.retryable, self.rate_limited, self.retry_after = retryable, rate_limited, retry_after


def _retry_after(value) -> float:
    try:
        seconds = float(value)
        return max(0, seconds) if math.isfinite(seconds) else 0
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 0


def _http_error(response, key, protocol):
    try:
        body = response.json()
        error = body.get('error') or body
        code = str(error.get('code') or error.get('type') or '')
        message = str(error.get('message') or '')
    except (ValueError, TypeError, AttributeError):
        code, message = '', str(getattr(response, 'text', ''))[:300]
    status = response.status_code
    text = (code + ' ' + message).lower()
    billing = any(word in text for word in ('budgetlimitexceeded', 'free allocated quota', 'arrearage', 'billoverdue')) or ('insufficient_quota' in text and protocol != 'qwen_mt' and 'throttling.' not in text)
    if status == 429 and not billing:
        message = '翻译接口触发请求次数或 Token 用量限制，已等待重试；若仍失败，可稍后仅重试本章失败文件'
        limited, retryable = True, True
    elif billing:
        message = '翻译账号的预算、免费额度或计费状态受限，请管理员检查阿里云控制台后重试'
        limited, retryable = False, False
    elif status == 401:
        message = '翻译服务认证失败，请管理员检查 API Key 与接口地域'
        limited, retryable = False, False
    else:
        limited, retryable = False, status in (408, 409, 425) or status >= 500
    # Never expose credentials even if an upstream gateway echoes its request.
    message = message.replace(key, '[已隐藏]') if key else message
    after = _retry_after(getattr(response, 'headers', {}).get('Retry-After'))
    return _HTTPProviderError(f'HTTP {status}{" · " + code if code else ""}：{message}',
                              retryable=retryable, rate_limited=limited, retry_after=after)


def _post(config: dict, payload: dict, *, on_wait=None, cancelled=None) -> dict:
    key = _key(config)
    if not key:
        raise ProviderError(f"Provider {config['name']} 未配置 API Key")
    settings = config.get("config", {})
    headers = {"Authorization":f"Bearer {key}","Content-Type":"application/json",**settings.get("headers",{})}
    url = config["base_url"].rstrip("/") + "/chat/completions"
    retries = min(8, max(0,int(settings.get("retries",3))))
    limiter = shared_limiter(config) if config.get('protocol') == 'qwen_mt' else None
    clock = limiter.clock if limiter else time.monotonic
    deadline = clock() + 600
    for attempt in range(retries + 1):
        if cancelled is not None and cancelled.is_set():
            raise RequestCancelled('本文件的翻译请求已停止')
        try:
            receipt = limiter.wait(estimate_request(payload), on_wait=on_wait, cancelled=cancelled, deadline=deadline) if limiter else None
        except ValueError as exc:
            raise ProviderError(str(exc)) from exc
        try:
            response = requests.post(url,headers=headers,json=payload,timeout=float(settings.get("timeout",120)))
            if response.status_code >= 400:
                raise _http_error(response, key, config.get('protocol'))
            result = response.json()
            if limiter and isinstance(result, dict):
                limiter.settle(receipt, (result.get('usage') or {}).get('total_tokens'))
            return result
        except (requests.RequestException, ValueError, ProviderError) as exc:
            if attempt >= retries or isinstance(exc, _HTTPProviderError) and not exc.retryable:
                raise ProviderError(str(exc)) from exc
            delay = float(settings.get("backoff",2)) * (2 ** attempt) + random.random()
            if isinstance(exc, _HTTPProviderError):
                delay = max(delay, exc.retry_after)
                if exc.rate_limited:
                    delay = max(delay, min(300, 65 * (2 ** attempt)))
            if on_wait:
                on_wait(f'接口暂时受限或连接中断，等待约 {math.ceil(delay)} 秒后自动重试')
            if limiter:
                limiter.pause(delay)
            else:
                if clock() + delay > deadline:
                    raise ProviderError('接口要求的等待时间超过本轮自动重试上限，请稍后重试失败文件') from exc
                time.sleep(delay)
    raise ProviderError("unreachable")


def _choice_text(response: dict) -> str:
    try:
        if response['choices'][0].get('finish_reason') == 'length':
            raise ProviderError('译文达到单次输出长度上限，未保存截断结果；请在管理设置提高单次输出上限后重试')
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderError("Provider 返回结构无 choices[0].message.content") from exc
    if not isinstance(content,str) or not content.strip():
        raise ProviderError("Provider 返回空译文")
    return content.strip()


def translate_qwen(config: dict, request: TranslationRequest, progress: Callable[[int,int],None]) -> dict[str,str]:
    settings = config.get("config",{})
    # Qwen-MT accepts one source text per request.  Parallelise only the network
    # calls, so each stable unit ID still maps to exactly one returned translation.
    concurrency = min(8, max(1, int(settings.get("concurrency", 4))))
    config = {**config, 'protocol': 'qwen_mt'}
    cancelled = threading.Event()
    errors, error_lock = [], threading.Lock()

    def translate_one(key: str, text: str) -> tuple[str, str]:
        if cancelled.is_set():
            raise RequestCancelled('本文件的翻译请求已停止')
        options = {"source_lang":request.source_lang,"target_lang":request.target_lang}
        if request.terms:
            options["terms"] = [{"source":t["source"],"target":t["target"]} for t in request.terms[:50]]
        if request.memory:
            options["tm_list"] = [{"source":m["source"],"target":m["target"]} for m in request.memory[:50]]
        if settings.get("domains"):
            options["domains"] = settings["domains"]
        payload = {"model":config["model"],"messages":[{"role":"user","content":text}],
                   "temperature":settings.get("temperature",0.1),"translation_options":options,
                   "max_tokens": min(max(256, token_count(text) * 3 + 128), max(256, int(settings.get('max_output_tokens', 8192))))}
        try:
            cap = max(256, int(settings.get('max_output_tokens', 8192)))
            for output_limit in dict.fromkeys((payload['max_tokens'], cap)):
                payload['max_tokens'] = output_limit
                cache_key = request_cache_key(config, payload)
                if request.cache_file_id:
                    from . import db
                    checkpoint = db.row('SELECT translated_text FROM translation_checkpoints WHERE file_id=? AND cache_key=?', (request.cache_file_id, cache_key))
                    if checkpoint:
                        return key, checkpoint['translated_text']
                response = _post(config, payload, on_wait=request.on_wait, cancelled=cancelled)
                if response.get('choices') and response['choices'][0].get('finish_reason') == 'length' and output_limit < cap:
                    continue
                translated = _choice_text(response)
                if request.cache_file_id:
                    db.execute('INSERT OR REPLACE INTO translation_checkpoints VALUES(?,?,?,?)', (request.cache_file_id, cache_key, translated, db.utcnow()))
                return key, translated
        except Exception as exc:
            with error_lock:
                if not errors:
                    errors.append(exc)
            cancelled.set()
            raise

    output: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="qwen-mt") as executor:
        futures = [executor.submit(translate_one, key, text) for key, text in request.units]
        try:
            for completed, future in enumerate(as_completed(futures), 1):
                key, translated = future.result()
                output[key] = translated
                progress(completed, len(request.units))
        except Exception:
            cancelled.set()
            for future in futures:
                future.cancel()
            if errors:
                raise errors[0]
            raise
    return output


def _json_object(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"Provider 未返回有效 JSON：{exc}") from exc
    if not isinstance(value,dict):
        raise ProviderError("Provider JSON 顶层必须是对象")
    return value


def translate_openai(config: dict, request: TranslationRequest, progress: Callable[[int,int],None]) -> dict[str,str]:
    settings = config.get("config",{})
    batch_size = max(1,int(settings.get("batch_size",20)))
    output = {}
    for offset in range(0,len(request.units),batch_size):
        batch = request.units[offset:offset+batch_size]
        body = {key:text for key,text in batch}
        term_text = "\n".join(f"{t['source']} => {t['target']}" for t in request.terms)
        prompt = settings.get("prompt") or "Translate each item faithfully from {source_lang} into {target_lang}. Return only a JSON object using the same keys."
        source_name = "the automatically detected source language" if request.source_lang == "auto" else request.source_lang
        prompt = prompt.format(source_lang=source_name,target_lang=request.target_lang)
        if term_text:
            prompt += "\nMandatory terminology:\n" + term_text
        payload = {"model":config["model"],"messages":[{"role":"system","content":prompt},
                   {"role":"user","content":json.dumps(body,ensure_ascii=False)}],"temperature":settings.get("temperature",0.1)}
        if settings.get("structured_output",True):
            payload["response_format"] = {"type":"json_object"}
        value = _json_object(_choice_text(_post(config,payload)))
        expected = {key for key,_ in batch}
        if set(value) != expected or not all(isinstance(value[k],str) for k in expected if k in value):
            raise ProviderError(f"Provider JSON 键集合不匹配：expected={sorted(expected)}, actual={sorted(value)}")
        output.update(value)
        progress(min(offset+len(batch),len(request.units)),len(request.units))
    return output


def translate(config: dict, request: TranslationRequest, progress=lambda a,b:None) -> dict[str,str]:
    if request.preserve_line_breaks and any('\n' in text or '\t' in text for _, text in request.units):
        # Keep one database unit per authored paragraph, but translate its
        # style groups independently. Uniformly styled sentences keep their
        # context across a soft break; headings and smaller details stay apart.
        flattened, segments_by_key = [], {}
        for ordinal, (key, text) in enumerate(request.units):
            segments = []
            lines = text.split('\n')
            groups = (request.line_groups or {}).get(key) or [1] * len(lines)
            if sum(groups) != len(lines):
                groups = [1] * len(lines)
            offset = 0
            for group_index, count in enumerate(groups):
                source_lines = lines[offset:offset+count]
                group_text = '\n'.join(source_lines)
                if group_index:
                    segments.append(('', '\n', None))
                if count > 1 and '\t' not in group_text and all(line.strip() for line in source_lines):
                    line_key = f"line:{ordinal}:{group_index}:group"
                    segments.append((line_key, group_text, source_lines))
                    flattened.append((line_key, ' '.join(source_lines)))
                else:
                    for index, line in enumerate(re.split(r'([\n\t])', group_text)):
                        line_key = f"line:{ordinal}:{group_index}:{index}"
                        segments.append((line_key, line, None))
                        if line.strip():
                            flattened.append((line_key, line))
                offset += count
            segments_by_key[key] = segments
        translated = translate(config, replace(request, units=flattened, preserve_line_breaks=False), progress) if flattened else {}
        if set(translated) != {key for key, _ in flattened}:
            raise ProviderError("Provider 返回的 PPT 分行译文缺项或包含未知 ID")
        return {key: ''.join(restore_soft_breaks(source_lines, translated[line_key]) if source_lines
                            else re.sub(r'[\r\n\t]+', ' ', translated[line_key]) if line.strip() else line
                            for line_key, line, source_lines in segments)
                for key, segments in segments_by_key.items()}
    if config["protocol"] == "qwen_mt":
        return translate_qwen(config,request,progress)
    if config["protocol"] == "mock":
        result = {key:f"[机翻]{text}" for key,text in request.units}
        progress(len(result),len(result))
        return result
    return translate_openai(config,request,progress)
