import os
import re
import copy
import json
import time
import socket
import ipaddress
import urllib.parse
import requests
from typing import TypedDict

os.environ["ANONYMIZED_TELEMETRY"] = "False"

try:
    from langgraph.graph import StateGraph, END
except ImportError:
    END = "__END__"

    class _CompiledStateGraph:
        def __init__(self, entry_point: str, nodes: dict, edges: dict, cond_edges: dict) -> None:
            self._entry = entry_point
            self._nodes = nodes
            self._edges = edges
            self._cond_edges = cond_edges

        def invoke(self, initial_state: dict) -> dict:
            state = dict(initial_state)
            curr = self._entry
            steps = 0
            while curr != END and steps < 32:
                steps += 1
                node_fn = self._nodes[curr]
                patch = node_fn(state)
                if isinstance(patch, dict):
                    state.update(patch)
                if curr in self._cond_edges:
                    router_fn, mapping = self._cond_edges[curr]
                    route_key = router_fn(state)
                    curr = mapping.get(route_key, END)
                elif curr in self._edges:
                    curr = self._edges[curr]
                else:
                    break
            return state

    class StateGraph:  # type: ignore[no-redef]
        def __init__(self, _state_cls: object) -> None:
            self._nodes: dict = {}
            self._edges: dict = {}
            self._cond_edges: dict = {}
            self._entry: str = ""

        def add_node(self, name: str, fn: object) -> None:
            self._nodes[name] = fn

        def set_entry_point(self, name: str) -> None:
            self._entry = name

        def add_edge(self, src: str, dst: str) -> None:
            self._edges[src] = dst

        def add_conditional_edges(self, src: str, router_fn: object, mapping: dict) -> None:
            self._cond_edges[src] = (router_fn, dict(mapping))

        def compile(self) -> _CompiledStateGraph:
            return _CompiledStateGraph(self._entry, self._nodes, self._edges, self._cond_edges)


from core.retriever import (
    retrieve_evidence_package,
    estimate_tokens,
    _get_nlc_and_scoring,
    normalize_lesson_name,
    reentrant_vram_guard as _reentrant_vram_guard,
)
from core.symbolic_engine import build_verified_skeleton
from core.validator import (
    validate_question,
    FORBIDDEN_PYTHON_PATTERNS,
    _extract_executable_python_snippets,
    _run_sandbox_verification,
    _NON_OUTPUT_QUESTION_CUES,
    _OUTPUT_QUESTION_CUES,
    _compute_sgk_citation_overlap,
    _extract_verbatim_sgk_sentences,
    _normalize_code_mau,
    _clean_sgk_citation,
    reverse_verify_dynamic_question,
)
from experiments.logger import log_generation_event

try:
    from student_module.sandbox.ast_gate import SecurityASTGate as _GenASTGate
    _GENERATOR_AST_GATE = _GenASTGate()
except ImportError:
    _GENERATOR_AST_GATE = None

try:
    from student_module.inference.redactor import PayloadRedactor as _GenPayloadRedactor
    _GENERATOR_REDACTOR = _GenPayloadRedactor()
except ImportError:
    _GENERATOR_REDACTOR = None


def _redact_pii_for_cloud(text: str, *, is_public_prompt: bool = False) -> str:
    """Tẩy PII tiếng Việt qua PayloadRedactor (Điều 20 NĐ 13/2023/NĐ-CP) trước khi gửi tới Cloud API."""
    raw = str(text or "")
    if not raw:
        return ""
    if _GENERATOR_REDACTOR is not None:
        cleaned, _cnt = _GENERATOR_REDACTOR.redact_text(raw, is_public_prompt=is_public_prompt)
        return cleaned
    cleaned = re.sub(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", "[REDACTED_EMAIL]", raw)
    cleaned = re.sub(r"(?<!\d)(?:\+84|0)[35789](?:[\s.\-]?\d){8}(?!\d)", "[REDACTED_PHONE]", cleaned)
    cleaned = re.sub(r"(?<!\d)0(?:0[1-9]|[1-8]\d|9[0-6])[0-3]\d{8}(?!\d)", "[REDACTED_ID]", cleaned)
    return cleaned


def _snippets_pass_pre_sandbox_security(snippets: list[str]) -> bool:
    """Chặn sớm FORBIDDEN_PYTHON_PATTERNS và SecurityASTGate trước khi auto-sync chạy mã LLM."""
    for snip in snippets:
        for pat, _desc in FORBIDDEN_PYTHON_PATTERNS:
            if re.search(pat, snip, flags=re.IGNORECASE):
                return False
        if _GENERATOR_AST_GATE is not None:
            insp = _GENERATOR_AST_GATE.inspect(
                snip,
                allowed_imports=("math", "random"),
                allow_global=True,
                allow_try_except=True,
            )
            if not insp.ok:
                return False
    return True

# ==============================================================================
# CẤU HÌNH OLLAMA TRỰC TIẾP & BỘ ĐỊNH TUYẾN CLOUD API (OPENAI-COMPATIBLE)
# ==============================================================================
OLLAMA_BASE_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
for _np_key in ("NO_PROXY", "no_proxy"):
    _np_parts = [p.strip() for p in os.environ.get(_np_key, "").split(",") if p.strip()]
    for _loop_h in ("localhost", "127.0.0.1", "::1"):
        if _loop_h not in _np_parts:
            _np_parts.append(_loop_h)
    os.environ[_np_key] = ",".join(_np_parts)
MODEL_NAME = "llama3.2_tinhoc10"
DEFAULT_SYSTEM_PROMPT = (
    "Bạn là trợ lý biên tập sư phạm Tin học 10 (SGK Kết nối tri thức). "
    "Chỉ xuất DUY NHẤT 1 đối tượng JSON hợp lệ đúng cấu trúc được yêu cầu, "
    "không kèm văn bản giải thích ngoài JSON."
)
CLOUD_API_TIMEOUT_SEC = 35.0
CLOUD_TEST_TIMEOUT_SEC = 15.0
CLOUD_RETRY_BACKOFF_SEC = 1.5
_SECRET_PATTERNS = (
    re.compile(r"(Bearer\s+)[^\s\"',;]+", flags=re.IGNORECASE),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{12,}\b"),
    re.compile(r"\bgsk_[0-9A-Za-z_\-]{12,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z_\-]{12,}\b"),
)


def _sanitize_secret(text: str, secret: str = "") -> str:
    """Ẩn tuyệt đối API key khỏi mọi log, traceback và thông báo trả về."""
    out = str(text or "")
    sec = str(secret or "").strip()
    if sec and len(sec) >= 4:
        out = out.replace(sec, "***")
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            out = pat.sub(r"\1***", out)
        else:
            out = pat.sub("***", out)
    return out


def normalize_llm_config(llm_config: dict | None = None) -> dict:
    """Chuẩn hóa cấu hình LLM; mặc định luôn là Local Ollama (llama3.2_tinhoc10)."""
    if not isinstance(llm_config, dict):
        return {
            "backend": "ollama",
            "base_url": OLLAMA_BASE_URL,
            "api_key": "",
            "model_id": MODEL_NAME,
            "fallback_local": False,
        }
    backend = str(llm_config.get("backend") or "ollama").strip().lower()
    if backend not in ("ollama", "cloud"):
        backend = "ollama"
    if backend == "ollama":
        return {
            "backend": "ollama",
            "base_url": str(llm_config.get("base_url") or OLLAMA_BASE_URL).strip().rstrip("/"),
            "api_key": "",
            "model_id": str(llm_config.get("model_id") or MODEL_NAME).strip() or MODEL_NAME,
            "fallback_local": False,
        }
    return {
        "backend": "cloud",
        "base_url": str(llm_config.get("base_url") or "").strip().rstrip("/"),
        "api_key": str(llm_config.get("api_key") or "").strip(),
        "model_id": str(llm_config.get("model_id") or "").strip(),
        "fallback_local": bool(llm_config.get("fallback_local", False)),
    }


def get_llm_backend_label(llm_config: dict | None = None) -> str:
    """Nhãn hiển thị Engine an toàn (tuyệt đối không chứa API key)."""
    cfg = normalize_llm_config(llm_config)
    if cfg["backend"] == "cloud":
        return f"Cloud API: {cfg['model_id'] or 'chưa chọn model'}"
    return f"Local Ollama: {cfg['model_id']}"


class SSRFBlockedError(ValueError):
    """Ngoại lệ bảo mật chặn SSRF khi Base URL Cloud API dùng HTTP hoặc trỏ tới IP nội bộ/loopback/metadata."""


class _CloudAPIError(RuntimeError):
    """Lỗi gọi Cloud API đã làm sạch thông tin nhạy cảm, phân biệt lỗi fatal vs transient."""

    def __init__(self, message: str, *, is_fatal: bool = False, status_code: int | None = None) -> None:
        super().__init__(message)
        self.is_fatal = bool(is_fatal)
        self.status_code = status_code


class CloudQuotaExhaustedError(_CloudAPIError):
    """Ngoại lệ khi Cloud API chạm giới hạn 429 sau retry hoặc hết quota ngày (ẩn tuyệt đối api_key)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, is_fatal=False, status_code=429)


_LAST_CLOUD_BATCH_TS: float = 0.0
CLOUD_BACKOFF_SCHEDULE: tuple[float, ...] = (2.0, 5.0, 12.0)


def _is_forbidden_ssrf_ip(ip_str: str) -> bool:
    clean_ip = str(ip_str or "").split("%", 1)[0].strip()
    addr = ipaddress.ip_address(clean_ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def validate_safe_public_https_url(base_url: str) -> str:
    """
    Kiểm định chống SSRF cho Base URL Cloud API (OWASP A10:2021 SSRF Prevention):
      1. Bắt buộc giao thức `https://`.
      2. Chặn `localhost`, tên miền nội bộ (`.local`, `.internal`, `.lan`, `.localhost`) và URL chứa thông tin đăng nhập.
      3. Chặn toàn bộ dải IPv4/IPv6 loopback, RFC1918 private, link-local / Cloud Metadata (`169.254.169.254`), multicast, reserved.
    """
    raw = str(base_url or "").strip()
    if not raw:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL của Cloud API đang để trống.")
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL của Cloud API bắt buộc sử dụng giao thức HTTPS.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL không được phép nhúng thông tin xác thực.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("SSRF_BLOCKED: Base URL thiếu tên miền hợp lệ.")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise SSRFBlockedError("SSRF_BLOCKED: Cổng kết nối trong Base URL không hợp lệ.") from exc
    if port < 1 or port > 65535:
        raise SSRFBlockedError("SSRF_BLOCKED: Cổng kết nối trong Base URL nằm ngoài miền 1..65535.")

    if host in {"localhost", "localhost.localdomain"} or host.endswith(
        (".local", ".internal", ".localhost", ".lan", ".home.arpa")
    ):
        raise SSRFBlockedError(f"SSRF_BLOCKED: Từ chối kết nối tới máy chủ nội bộ '{host}'.")

    try:
        if _is_forbidden_ssrf_ip(host):
            raise SSRFBlockedError(f"SSRF_BLOCKED: Địa chỉ IP '{host}' thuộc dải nội bộ/loopback/metadata bị cấm.")
        return raw.rstrip("/")
    except ValueError as exc:
        if isinstance(exc, SSRFBlockedError):
            raise

    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        addr_infos = []

    for _family, _socktype, _proto, _canon, sockaddr in addr_infos:
        resolved_ip = str(sockaddr[0]) if sockaddr else ""
        if resolved_ip:
            try:
                if _is_forbidden_ssrf_ip(resolved_ip):
                    raise SSRFBlockedError(
                        f"SSRF_BLOCKED: Tên miền '{host}' phân giải ra địa chỉ nội bộ/loopback '{resolved_ip}' bị cấm."
                    )
            except ValueError as exc:
                if isinstance(exc, SSRFBlockedError):
                    raise

    return raw.rstrip("/")


def _extract_retry_after_sec(exc: Exception) -> float | None:
    """Đọc header Retry-After (giây) từ response lỗi HTTP 429 nếu nhà cung cấp có trả."""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    val = None
    try:
        for k in ("retry-after", "Retry-After"):
            if k in headers:
                val = headers[k]
                break
        if val is None and hasattr(headers, "get"):
            val = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:
        return None
    if val is None:
        return None
    try:
        parsed = float(str(val).strip())
        return max(0.0, min(60.0, parsed))
    except ValueError:
        return None


def _pace_cloud_batch_request(min_interval_sec: float | None = None) -> None:
    """Giãn cách tối thiểu giữa các request lên Cloud API để tránh chạm giới hạn RPM."""
    global _LAST_CLOUD_BATCH_TS
    if min_interval_sec is None:
        try:
            min_interval_sec = float(os.environ.get("CLOUD_MIN_INTERVAL_SEC", "4.0"))
        except ValueError:
            min_interval_sec = 4.0
    gap = max(0.0, float(min_interval_sec or 0.0))
    now = time.monotonic()
    if gap > 0.0 and _LAST_CLOUD_BATCH_TS > 0.0:
        wait = gap - (now - _LAST_CLOUD_BATCH_TS)
        if wait > 0.0:
            time.sleep(wait)
    _LAST_CLOUD_BATCH_TS = time.monotonic()


def _extract_http_status_code(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    resp_code = getattr(resp, "status_code", None)
    if isinstance(resp_code, int):
        return resp_code
    return None


def _ssrf_httpx_request_hook(request) -> None:
    """Chốt chặn SSRF ở tầng transport httpx: kiểm định mọi URL thực thi thực tế và khóa chuyển hướng 30x."""
    validate_safe_public_https_url(str(request.url))


def _make_openai_client(api_key: str, base_url: str, timeout: float):
    """Khởi tạo openai.OpenAI với timeout rõ ràng, tắt follow_redirects chống SSRF 302 và max_retries=0."""
    try:
        import httpx
        import openai
    except ImportError as e:
        raise _CloudAPIError(
            "Thiếu thư viện `openai`/`httpx`. Hãy chạy `pip install openai python-dotenv`.",
            is_fatal=True,
        ) from e
    safe_http_client = httpx.Client(
        timeout=float(timeout),
        follow_redirects=False,
        event_hooks={"request": [_ssrf_httpx_request_hook]},
    )
    return openai.OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=float(timeout),
        max_retries=0,
        http_client=safe_http_client,
    )


def _validate_cloud_config(llm_config: dict | None) -> dict:
    cfg = normalize_llm_config(llm_config)
    if cfg["backend"] != "cloud":
        raise _CloudAPIError("Chưa chọn chế độ Cloud API.", is_fatal=True)
    if not cfg["base_url"]:
        raise _CloudAPIError("Chưa nhập Base URL của Cloud API.", is_fatal=True)
    cfg["base_url"] = validate_safe_public_https_url(cfg["base_url"])
    if not cfg["model_id"]:
        raise _CloudAPIError("Chưa nhập Model ID của Cloud API.", is_fatal=True)
    if not cfg["api_key"]:
        raise _CloudAPIError(
            "Chưa nhập API Key cho Cloud API (vui lòng nhập key hoặc bật tự động chuyển về Local Ollama).",
            is_fatal=True,
            status_code=401,
        )
    return cfg


def _build_cloud_chat_kwargs(
    system_prompt: str,
    user_prompt: str,
    model_id: str,
    base_url: str,
    *,
    temperature: float = 0.15,
    max_tokens: int | None = None,
    use_max_completion_tokens: bool = True,
    use_response_format: bool = True,
    use_reasoning_effort: bool = True,
) -> dict:
    """Dựng payload chuẩn OpenAI-compatible (KHÔNG gửi logprobs/logit_bias/top_logprobs/messages[].name)."""
    messages: list[dict[str, str]] = []
    if str(system_prompt or "").strip():
        messages.append({"role": "system", "content": str(system_prompt).strip()})
    messages.append({"role": "user", "content": str(user_prompt)})

    kwargs: dict = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
        "n": 1,
    }
    if max_tokens is not None:
        if use_max_completion_tokens:
            kwargs["max_completion_tokens"] = int(max_tokens)
        else:
            kwargs["max_tokens"] = int(max_tokens)
    if use_response_format:
        kwargs["response_format"] = {"type": "json_object"}
    if use_reasoning_effort and "generativelanguage.googleapis.com" in base_url.lower():
        kwargs["reasoning_effort"] = "low"
    return kwargs


def _call_cloud_openai_compatible_with_meta(
    system_prompt: str,
    user_prompt: str,
    llm_config: dict,
    *,
    temperature: float = 0.15,
    max_tokens: int | None = None,
    timeout_sec: float = CLOUD_API_TIMEOUT_SEC,
    min_interval_sec: float | None = None,
) -> tuple[str, str]:
    """
    Gọi endpoint chuẩn OpenAI-compatible (Gemini / Groq / Custom) và trả về (content, finish_reason):
      - Kiểm định chống SSRF bắt buộc trên Base URL (chỉ cho phép HTTPS public IP).
      - Tẩy sạch PII tiếng Việt qua PayloadRedactor trước khi gửi gói tin ra ngoài biên.
      - Điều tiết RPM (_pace_cloud_batch_request) + đọc header Retry-After + Exponential Backoff 3 vòng (2s, 5s, 12s).
      - Ưu tiên max_completion_tokens khi có truyền max_tokens; tự fallback sang max_tokens nếu server trả 400.
      - Tự bỏ response_format / reasoning_effort nếu server trả 400 không hỗ trợ.
      - Tuyệt đối không để lộ api_key trong log, traceback hay thông báo lỗi.
    """
    cfg = _validate_cloud_config(llm_config)
    api_key = cfg["api_key"]
    base_url = cfg["base_url"]
    model_id = cfg["model_id"]
    redacted_system = _redact_pii_for_cloud(system_prompt, is_public_prompt=True)
    redacted_user = _redact_pii_for_cloud(user_prompt, is_public_prompt=True)
    client = _make_openai_client(api_key=api_key, base_url=base_url, timeout=timeout_sec)

    use_max_completion_tokens = True
    use_response_format = True
    use_reasoning_effort = "generativelanguage.googleapis.com" in base_url.lower()
    dropped_max_completion = False
    dropped_compat_param = False
    transient_retries = 0
    max_transient_retries = len(CLOUD_BACKOFF_SCHEDULE)
    try:
        backoff_scale = max(0.0, float(os.environ.get("CLOUD_RETRY_BACKOFF_SCALE", "1.0")))
    except ValueError:
        backoff_scale = 1.0

    while True:
        _pace_cloud_batch_request(min_interval_sec)
        kwargs = _build_cloud_chat_kwargs(
            redacted_system,
            redacted_user,
            model_id,
            base_url,
            temperature=temperature,
            max_tokens=max_tokens,
            use_max_completion_tokens=use_max_completion_tokens,
            use_response_format=use_response_format,
            use_reasoning_effort=use_reasoning_effort,
        )
        try:
            resp = client.chat.completions.create(**kwargs)
            choice = resp.choices[0] if getattr(resp, "choices", None) else None
            finish_reason = str(getattr(choice, "finish_reason", "") or "").strip()
            msg = getattr(choice, "message", None)
            content = getattr(msg, "content", "") if msg is not None else ""
            if isinstance(content, list):
                content = "".join(
                    str(part.get("text", "")) if isinstance(part, dict) else str(getattr(part, "text", ""))
                    for part in content
                )
            return str(content or "").strip(), finish_reason
        except Exception as exc:
            status = _extract_http_status_code(exc)
            raw_msg = _sanitize_secret(str(exc), api_key)
            low_msg = raw_msg.lower()
            exc_name = type(exc).__name__.lower()

            # Lỗi 400 do endpoint chưa hỗ trợ max_completion_tokens -> fallback sang max_tokens
            if (
                status == 400
                and max_tokens is not None
                and use_max_completion_tokens
                and not dropped_max_completion
                and "max_completion_tokens" in low_msg
            ):
                dropped_max_completion = True
                use_max_completion_tokens = False
                continue

            # Lỗi 400 liên quan response_format hoặc reasoning_effort -> thử lại 1 lần bỏ tham số đó
            if status == 400 and not dropped_compat_param and (
                "response_format" in low_msg or "reasoning_effort" in low_msg or "json_object" in low_msg
            ):
                dropped_compat_param = True
                if "response_format" in low_msg or "json_object" in low_msg:
                    use_response_format = False
                if "reasoning_effort" in low_msg:
                    use_reasoning_effort = False
                continue

            # Lỗi xác thực / không có quyền / sai model -> báo rõ tiếng Việt (cho phép fallback_local nếu đã bật)
            if status in (401, 403):
                raise _CloudAPIError(
                    f"Xác thực Cloud API thất bại (HTTP {status}). Vui lòng kiểm tra lại API Key hoặc quyền truy cập.",
                    is_fatal=True,
                    status_code=status,
                ) from None
            if status == 404:
                raise _CloudAPIError(
                    f"Không tìm thấy endpoint hoặc Model ID `{model_id}` (HTTP 404). Vui lòng kiểm tra Base URL / Model ID.",
                    is_fatal=True,
                    status_code=status,
                ) from None
            if status == 400:
                raise _CloudAPIError(
                    f"Yêu cầu Cloud API không hợp lệ (HTTP 400): {raw_msg[:180]}",
                    is_fatal=True,
                    status_code=400,
                ) from None

            if status == 429:
                is_daily_quota = any(
                    k in low_msg for k in ("per day", "daily", "rpd", "billing", "insufficient_quota")
                )
                if is_daily_quota:
                    raise CloudQuotaExhaustedError(
                        "Cloud API đã hết hạn mức ngày/tài khoản (HTTP 429 Quota Exhausted)."
                    ) from None

            # Lỗi tạm thời (429 RPM, 5xx, timeout, mất mạng) -> đọc Retry-After hoặc Exponential Backoff 3 vòng (2s, 5s, 12s)
            is_transient = (
                status == 429
                or (status is not None and status >= 500)
                or "timeout" in exc_name
                or "timeout" in low_msg
                or "connection" in exc_name
                or "connection" in low_msg
            )
            if is_transient and transient_retries < max_transient_retries:
                retry_after = _extract_retry_after_sec(exc) if status == 429 else None
                sched_wait = CLOUD_BACKOFF_SCHEDULE[transient_retries]
                wait_sec = retry_after if retry_after is not None else sched_wait
                transient_retries += 1
                time.sleep(min(wait_sec * backoff_scale, 60.0))
                continue

            if status == 429:
                raise CloudQuotaExhaustedError(
                    "Cloud API chạm giới hạn tần suất (HTTP 429) sau 3 vòng thử lại. Vui lòng thử lại sau hoặc bật chuyển về Local Ollama."
                ) from None
            if status is not None and status >= 500:
                raise _CloudAPIError(
                    f"Máy chủ Cloud API tạm thời lỗi (HTTP {status}).",
                    is_fatal=False,
                    status_code=status,
                ) from None
            if "timeout" in exc_name or "timeout" in low_msg:
                raise _CloudAPIError(
                    f"Hết thời gian chờ phản hồi từ Cloud API ({timeout_sec:.0f}s).",
                    is_fatal=False,
                ) from None
            if "connection" in exc_name or "connection" in low_msg:
                raise _CloudAPIError(
                    "Không kết nối được tới máy chủ Cloud API. Vui lòng kiểm tra mạng và Base URL.",
                    is_fatal=False,
                ) from None
            raise _CloudAPIError(
                f"Lỗi gọi Cloud API: {raw_msg[:180]}",
                is_fatal=False,
                status_code=status,
            ) from None


def _call_cloud_openai_compatible(
    system_prompt: str,
    user_prompt: str,
    llm_config: dict,
    *,
    temperature: float = 0.15,
    max_tokens: int | None = None,
    timeout_sec: float = CLOUD_API_TIMEOUT_SEC,
    min_interval_sec: float | None = None,
) -> str:
    """Wrapper trả về chuỗi content thuần từ endpoint chuẩn OpenAI-compatible."""
    content, _finish_reason = _call_cloud_openai_compatible_with_meta(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        llm_config=llm_config,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_sec=timeout_sec,
        min_interval_sec=min_interval_sec,
    )
    return content


def _json_contains_ok(obj) -> bool:
    """Kiểm tra đệ quy xem JSON đã parse có chứa giá trị 'ok' (không phân biệt hoa/thường) không."""
    if isinstance(obj, str):
        return obj.strip().lower() == "ok" or "ok" in obj.strip().lower()
    if isinstance(obj, dict):
        return any(_json_contains_ok(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_json_contains_ok(item) for item in obj)
    return False


def test_cloud_api_connection(llm_config: dict) -> dict:
    """Kiểm tra nhanh kết nối Cloud API (max_completion_tokens/max_tokens=256, timeout=15s)."""
    cfg = normalize_llm_config(llm_config)
    api_key = cfg.get("api_key", "")
    t0 = time.perf_counter()
    try:
        raw, finish_reason = _call_cloud_openai_compatible_with_meta(
            system_prompt='Trả về duy nhất JSON: {"status": "ok"}',
            user_prompt='Kiểm tra kết nối. Chỉ trả về {"status": "ok"}.',
            llm_config=cfg,
            temperature=0.0,
            max_tokens=256,
            timeout_sec=CLOUD_TEST_TIMEOUT_SEC,
            min_interval_sec=0.0,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        safe_raw = _sanitize_secret(raw, api_key)
        parsed = _extract_json_object(safe_raw)
        if parsed and _json_contains_ok(parsed):
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "model": cfg["model_id"],
                "finish_reason": finish_reason,
                "message": f"Kết nối thành công tới `{cfg['model_id']}` ({latency_ms} ms, JSON hợp lệ).",
            }
        if safe_raw.strip() and "ok" in safe_raw.lower():
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "model": cfg["model_id"],
                "finish_reason": finish_reason,
                "message": (
                    f"Kết nối thành công tới `{cfg['model_id']}` ({latency_ms} ms). "
                    "Lưu ý: endpoint trả text thuần chứa 'ok' (không phải JSON chuẩn — có thể endpoint chưa hỗ trợ response_format)."
                ),
            }
        preview = re.sub(r"\s+", " ", safe_raw).strip()[:120]
        fr_label = finish_reason or "unknown"
        detail = f'preview="{preview}"' if preview else "phản hồi rỗng (có thể model suy luận đã dùng hết token)"
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model": cfg["model_id"],
            "finish_reason": finish_reason,
            "message": f"Phản hồi test chưa đạt ({latency_ms} ms, finish_reason={fr_label}): {detail}.",
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model": cfg["model_id"],
            "message": _sanitize_secret(str(exc), api_key),
        }


def list_cloud_models(llm_config: dict) -> dict:
    """Tải danh sách Model ID từ endpoint OpenAI-compatible (không crash nếu endpoint chặn)."""
    cfg = normalize_llm_config(llm_config)
    api_key = cfg.get("api_key", "")
    if not cfg.get("base_url") or not api_key:
        return {
            "ok": False,
            "models": [],
            "message": "Vui lòng nhập đầy đủ Base URL và API Key trước khi tải danh sách model.",
        }
    try:
        safe_base_url = validate_safe_public_https_url(cfg["base_url"])
        client = _make_openai_client(api_key=api_key, base_url=safe_base_url, timeout=CLOUD_TEST_TIMEOUT_SEC)
        resp = client.models.list()
        models: list[str] = []
        for item in getattr(resp, "data", None) or []:
            mid = str(getattr(item, "id", "") or "").strip()
            if mid.startswith("models/"):
                mid = mid[len("models/"):]
            if mid and mid not in models:
                models.append(mid)
        models.sort()
        return {
            "ok": True,
            "models": models,
            "message": f"Đã tải {len(models)} model từ endpoint." if models else "Endpoint không trả về model nào.",
        }
    except Exception as exc:
        status = _extract_http_status_code(exc)
        if status in (401, 403):
            msg = f"Không có quyền tải danh sách model (HTTP {status}). Vui lòng kiểm tra API Key."
        else:
            msg = f"Không tải được danh sách model: {_sanitize_secret(str(exc), api_key)[:160]}"
        return {"ok": False, "models": [], "message": msg}
MAX_RETRIES = 2
MAX_PROMPT_TOKENS = 1200
PROMPT_TARGET = 1100
DEFAULT_NUM_PREDICT = 520
ADAPTIVE_NUM_PREDICT = {
    "MCQ": 380,
    "SHORT_ANSWER": 360,
    "TRUE_FALSE": 620,
    "ESSAY_CODE": 520,
}
NEURAL_POLISH_NUM_PREDICT = {
    "MCQ": 130,
    "SHORT_ANSWER": 120,
    "TRUE_FALSE": 220,
    "ESSAY_CODE": 140,
}
USE_NEURO_SYMBOLIC = True
DEFAULT_REQUEST_TIMEOUT = 120


DEFAULT_OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "2048"))
_OLLAMA_DOWN_UNTIL: float = 0.0


def is_ollama_temporarily_down() -> bool:
    return time.monotonic() < _OLLAMA_DOWN_UNTIL


def mark_ollama_temporarily_down(ttl_sec: float = 5.0) -> None:
    global _OLLAMA_DOWN_UNTIL
    _OLLAMA_DOWN_UNTIL = time.monotonic() + max(0.5, float(ttl_sec))


def call_ollama_json(
    prompt_text: str,
    temperature: float = 0.15,
    num_predict: int = DEFAULT_NUM_PREDICT,
    timeout_sec: int = DEFAULT_REQUEST_TIMEOUT,
    num_ctx: int = DEFAULT_OLLAMA_NUM_CTX,
    seed: int | None = None,
) -> str:
    """
    Gọi trực tiếp Ollama /api/chat cục bộ với format='json', giới hạn num_predict, stop tokens & timeout=120s,
    đồng bộ num_ctx=2048 + VRAMCoordinator FIFO để ngăn mô hình 3B sinh lan man và giữ ổn định 4GB VRAM trên RTX 3050.
    """
    global _OLLAMA_DOWN_UNTIL
    if is_ollama_temporarily_down():
        raise requests.ConnectionError(
            f"Ollama ({OLLAMA_BASE_URL}) hiện chưa phản hồi (circuit-breaker 5s đang kích hoạt)."
        )

    options_dict: dict = {
        "num_ctx": num_ctx,
        "temperature": temperature,
        "repeat_penalty": 1.15,
        "num_predict": num_predict,
        "stop": ["\n\n\n", "```"],
    }
    if seed is not None:
        options_dict["seed"] = int(seed)

    payload = {
        "model": MODEL_NAME,
        "messages": [{"role": "user", "content": prompt_text}],
        "format": "json",
        "stream": False,
        "keep_alive": "5m",
        "options": options_dict,
    }
    connect_timeout = min(2.0, float(timeout_sec))
    req_timeout = (connect_timeout, float(timeout_sec))
    last_err = None
    with _reentrant_vram_guard():
        for http_try in range(2):
            try:
                resp = requests.post(
                    f"{OLLAMA_BASE_URL}/api/chat",
                    json=payload,
                    timeout=req_timeout,
                )
                if resp.status_code >= 500 and http_try == 0:
                    time.sleep(1.0)
                    continue
                resp.raise_for_status()
                _OLLAMA_DOWN_UNTIL = 0.0
                data = resp.json()
                return str(data.get("message", {}).get("content", "")).strip()
            except (requests.ConnectTimeout, requests.ConnectionError) as e:
                mark_ollama_temporarily_down(5.0)
                raise e
            except requests.RequestException as e:
                last_err = e
                resp_obj = getattr(e, "response", None)
                st_code = getattr(resp_obj, "status_code", None)
                if st_code in (403, 502, 503):
                    mark_ollama_temporarily_down(5.0)
                    raise
                if http_try == 0:
                    time.sleep(1.0)
                    continue
                raise
    if last_err:
        raise last_err
    return ""


class AgentState(TypedDict):
    bai_hoc: str
    chu_de_chi_tiet: str
    loai_cau_hoi: str
    muc_do: str
    chi_bao_NLc: list[str]
    use_neuro_symbolic: bool
    avoid_snippets: list[str]
    used_blueprint_ids: list[str]
    recent_blueprint_ids: list[str]
    blueprint_id: str
    symbolic_skeleton: dict
    evidence_package: dict
    prompt_tokens: int
    question_json: dict
    best_question_json: dict
    best_validation: dict
    best_score: float
    validation_result: dict
    rubric_9_criteria: dict
    feedback: str
    is_pass: bool
    retry_count: int
    latency_sec: float
    log_timestamp: str
    inference_provider: str
    llm_config: dict
    used_local_fallback: bool
    llm_backend_used: str


# ==============================================================================
# BỘ PHÂN TÍCH JSON AN TOÀN CHO LLM (LOCAL 3B & CLOUD API)
# ==============================================================================

def _extract_json_object(raw_text: str) -> dict:
    """Trích xuất và giải mã JSON an toàn kể cả khi LLM sinh markdown fence hoặc lời dẫn thừa."""
    if not raw_text:
        return {}
    cleaned = str(raw_text).strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    else:
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    candidate = cleaned[start: end + 1]

    for attempt in (
        lambda s: json.loads(s),
        lambda s: json.loads(s, strict=False),
        lambda s: json.loads(re.sub(r",\s*([}\]])", r"\1", s), strict=False),
    ):
        try:
            obj = attempt(candidate)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {}


_parse_llm_json = _extract_json_object


def _build_json_schema_hint(loai: str) -> str:
    if loai == "MCQ":
        return (
            '{\n'
            '  "trich_dan_sgk": "Chép NGUYÊN VĂN 1 câu từ mục BẰNG CHỨNG SGK ở trên",\n'
            '  "cau_hoi": "Câu hỏi Python cụ thể (có thể kèm đoạn mã 3-5 dòng)",\n'
            '  "A": "Nội dung cụ thể A",\n'
            '  "B": "Nội dung cụ thể B",\n'
            '  "C": "Nội dung cụ thể C",\n'
            '  "D": "Nội dung cụ thể D",\n'
            '  "dap_an": "B",\n'
            '  "giai_thich": "Giải thích cụ thể vì sao đáp án đúng theo cú pháp Python"\n'
            '}'
        )
    if loai == "TRUE_FALSE":
        return (
            '{\n'
            '  "trich_dan_sgk": "Chép NGUYÊN VĂN 1 câu từ mục BẰNG CHỨNG SGK ở trên",\n'
            '  "cau_hoi_chung": "Cho đoạn chương trình Python sau:\\n...\\nXét các phát biểu sau:",\n'
            '  "a": {"menh_de": "Nhận định cụ thể a", "dap_an": "Đúng", "giai_thich": "Giải thích cụ thể a"},\n'
            '  "b": {"menh_de": "Nhận định cụ thể b", "dap_an": "Sai", "giai_thich": "Giải thích cụ thể b"},\n'
            '  "c": {"menh_de": "Nhận định cụ thể c", "dap_an": "Đúng", "giai_thich": "Giải thích cụ thể c"},\n'
            '  "d": {"menh_de": "Nhận định cụ thể d", "dap_an": "Sai", "giai_thich": "Giải thích cụ thể d"}\n'
            '}'
        )
    if loai == "SHORT_ANSWER":
        return (
            '{\n'
            '  "trich_dan_sgk": "Chép NGUYÊN VĂN 1 câu từ mục BẰNG CHỨNG SGK ở trên",\n'
            '  "cau_hoi": "Cho đoạn chương trình Python sau:\\n...\\nGiá trị in ra màn hình là bao nhiêu?",\n'
            '  "dap_an_ngan": "1 giá trị số hoặc xâu ngắn duy nhất",\n'
            '  "giai_thich": "Giải thích từng bước chạy đoạn mã"\n'
            '}'
        )
    return (
        '{\n'
        '  "trich_dan_sgk": "Chép NGUYÊN VĂN 1 câu từ mục BẰNG CHỨNG SGK ở trên",\n'
        '  "tinh_huong": "Mô tả bài toán kèm dữ liệu cụ thể (VD: A = [3, 8, 2, 5])",\n'
        '  "yeu_cau_hoc_sinh": "Yêu cầu viết chương trình Python lớp 10",\n'
        '  "dap_an_mau": "Mã Python 3 thuần lớp 10 chạy được không lỗi",\n'
        '  "tieu_chi_cham_diem": ["Tiêu chí 1 (0.3đ)", "Tiêu chí 2 (0.4đ)", "Tiêu chí 3 (0.3đ)"]\n'
        '}'
    )


def _format_one_shot_block(
    exam_template: dict,
    bai_hoc: str = "",
    sgk_chunks: list[dict] | None = None,
    loai: str = "",
) -> str:
    """
    Định dạng ví dụ 1-shot chuẩn JSON (đặc biệt giúp LLM 3B giữ đúng \\n và thụt lề 4 dấu cách
    cho TRUE_FALSE / ESSAY_CODE), đồng thời làm sạch mọi hằng mẫu cũ và dùng mẫu có `def`
    riêng cho nhóm Bài 26–28 để đạt ngay lượt đầu.
    """
    one_shot = exam_template.get("vi_du_1shot")
    if not isinstance(one_shot, dict) or not one_shot:
        return ""
    sample_cite = one_shot.get("trich_dan_sgk", "")
    if sgk_chunks:
        first_chunk = str(sgk_chunks[0].get("content", "")).strip()
        for sent in re.split(r"(?<=[.!?])\s+|\n", first_chunk):
            sent_c = sent.strip()
            if 40 <= len(sent_c) <= 160:
                sample_cite = sent_c
                break

    # Với Bài 19 TRUE_FALSE, cung cấp mẫu cấu trúc có if/else thụt lề 4 dấu cách chuẩn xác
    if bai_hoc == "Bài 19" and loai == "TRUE_FALSE":
        ordered_shot = {
            "trich_dan_sgk": sample_cite,
            "cau_hoi_chung": "Cho đoạn chương trình Python sau:\na = 12\nif a >= 10:\n    print('Dat')\nelse:\n    print('Chua')\nXét các phát biểu sau:",
            "a": {"menh_de": "Biểu thức điều kiện a >= 10 nhận giá trị True.", "dap_an": "Đúng", "giai_thich": "Vì a = 12 lớn hơn 10 nên a >= 10 cho giá trị True."},
            "b": {"menh_de": "Chương trình thực hiện nhánh else và in ra 'Chua'.", "dap_an": "Sai", "giai_thich": "Điều kiện đúng nên chỉ thực hiện nhánh if, bỏ qua nhánh else."},
            "c": {"menh_de": "Kết quả in ra màn hình là 'Dat'.", "dap_an": "Đúng", "giai_thich": "Nhánh if được thực hiện nên lệnh print('Dat') chạy."},
            "d": {"menh_de": "Câu lệnh if trong Python không cần dấu hai chấm (:).", "dap_an": "Sai", "giai_thich": "Cú pháp câu lệnh if bắt buộc có dấu hai chấm (:) cuối dòng điều kiện."},
        }
    # Với nhóm Bài 26-28 (Hàm & Phạm vi biến), cung cấp mẫu cấu trúc có `def` đúng trọng tâm bài học
    elif bai_hoc in ("Bài 26", "Bài 27", "Bài 28") and loai == "TRUE_FALSE":
        ordered_shot = {
            "trich_dan_sgk": sample_cite,
            "cau_hoi_chung": "Cho đoạn chương trình Python sau:\ndef nhan_doi(p):\n    return p * 2\nprint(nhan_doi(6))\nXét các phát biểu sau:",
            "a": {"menh_de": "Hàm được định nghĩa bằng từ khóa def với tên nhan_doi.", "dap_an": "Đúng", "giai_thich": "Dòng đầu dùng từ khóa def để định nghĩa hàm nhan_doi."},
            "b": {"menh_de": "Hàm nhan_doi không có tham số đầu vào.", "dap_an": "Sai", "giai_thich": "Hàm có 1 tham số hình thức là p."},
            "c": {"menh_de": "Kết quả in ra màn hình là 12.", "dap_an": "Đúng", "giai_thich": "Khi gọi nhan_doi(6), hàm trả về 6 * 2 = 12."},
            "d": {"menh_de": "Lệnh return kết thúc vòng lặp for trong hàm.", "dap_an": "Sai", "giai_thich": "Hàm không có vòng lặp; return dùng để trả về giá trị của hàm."},
        }
    elif bai_hoc in ("Bài 26", "Bài 27", "Bài 28") and loai == "ESSAY_CODE":
        ordered_shot = {
            "trich_dan_sgk": sample_cite,
            "tinh_huong": "Cho hai số nguyên m = 4 và n = 9.",
            "yeu_cau_hoc_sinh": "Viết hàm def tinh_hieu(m, n) trả về hiệu m - n và in kết quả gọi hàm.",
            "dap_an_mau": "def tinh_hieu(m, n):\n    return m - n\nprint(tinh_hieu(4, 9))",
            "tieu_chi_cham_diem": ["Định nghĩa đúng hàm bằng từ khóa def (0.4đ)", "Dùng return trả về đúng biểu thức (0.3đ)", "Gọi hàm và in kết quả chính xác (0.3đ)"],
        }
    elif bai_hoc == "Bài 21" and loai == "SHORT_ANSWER":
        ordered_shot = {
            "trich_dan_sgk": sample_cite,
            "cau_hoi": "Cho đoạn chương trình Python sau:\nk = 1\ntong = 0\nwhile k <= 4:\n    tong = tong + k\n    k = k + 1\nprint(tong)\nKết quả in ra màn hình là bao nhiêu?",
            "dap_an_ngan": "10",
            "giai_thich": "Vòng lặp while chạy với k = 1, 2, 3, 4 nên tong = 1 + 2 + 3 + 4 = 10.",
        }
    else:
        ordered_shot = {"trich_dan_sgk": sample_cite}
        for k, v in one_shot.items():
            if k != "trich_dan_sgk":
                ordered_shot[k] = v

    compact = json.dumps(ordered_shot, ensure_ascii=False, separators=(",", ":"))
    # Làm sạch triệt để các hằng số/chuỗi 1-shot bị cấm trong Validator
    for old_tok, new_tok in (
        ("x = 7", "m = 9"),
        ("'Chan'", "'Dat'"),
        ('"Chan"', '"Dat"'),
        ("'Le'", "'Chua'"),
        ('"Le"', '"Chua"'),
        ("Chan", "Dat"),
        ("Le", "Chua"),
        ("range(1, 5)", "range(2, 6)"),
        ("[7, 4, 9, 6, 8]", "[3, 8, 2, 5, 11]"),
    ):
        compact = compact.replace(old_tok, new_tok)
    return (
        f"\n### MẪU CẤU TRÚC JSON (CHỈ THAM KHẢO ĐỊNH DẠNG KHÓA & XUỐNG DÒNG \\n, TỰ TẠO BÀI MỚI CHO {bai_hoc} THEO HẠT GIỐNG):\n"
        f"{compact}\n"
    )


_SGK_HINT_PREFIX_RE = re.compile(
    r"^(?:Gợi ý|Ví dụ|Chú ý|Lưu ý)\s*:.*?(?=(?:Trong|Cho|Viết|Lệnh|Biến|Hàm|Danh sách|Xâu|Giả sử|Hãy|Xét|Kết quả|Giá trị|Một|Chương trình|Đoạn|Câu hỏi)\b)",
    flags=re.I | re.S,
)
_SGK_HINT_FALLBACK_RE = re.compile(
    r"^(?:Gợi ý|Ví dụ|Chú ý|Lưu ý)\s*:[^\n.]*(?:\.\s+|\n+)",
    flags=re.I,
)
_HERON_INLINE_RE = re.compile(
    r"(?:Gợi ý\s*:\s*)?Công\s+thức\s+Heron[^\n.]*(?:\.\s*|\n+)",
    flags=re.I,
)
_LEADING_QUESTION_TAG_RE = re.compile(r"^(?:Câu\s+hỏi|Đề\s+bài)\s*:\s*", flags=re.I)


def _strip_sgk_hint_prefix(stem: str) -> str:
    """Cắt sạch mọi tiền tố 'Câu hỏi:', 'Đề bài:', 'Gợi ý: Công thức Heron...', 'Ví dụ:...', 'Chú ý:...', 'Lưu ý:...' ở đầu đề bài."""
    s = str(stem or "").strip()
    if not s:
        return s
    cleaned = s
    for _ in range(3):
        prev = cleaned
        cleaned = _LEADING_QUESTION_TAG_RE.sub("", cleaned).strip()
        cleaned = _HERON_INLINE_RE.sub("", cleaned).strip()
        cleaned = _SGK_HINT_FALLBACK_RE.sub("", cleaned).strip()
        cleaned = _SGK_HINT_PREFIX_RE.sub("", cleaned).strip()
        cleaned = _LEADING_QUESTION_TAG_RE.sub("", cleaned).strip()
        if cleaned == prev:
            break
    return cleaned if cleaned else s


def _auto_sync_short_answer_with_sandbox(parsed: dict) -> dict:
    """
    Với SHORT_ANSWER có đoạn mã Python chạy không lỗi trên Sandbox và in ra stdout
    (dù là số như 20 hay ký tự/xâu ngắn như 'H'), ép dap_an_ngan = stdout.strip() chính xác 100%.
    """
    if not isinstance(parsed, dict) or not parsed:
        return parsed

    snippets = _extract_executable_python_snippets(parsed, "SHORT_ANSWER")
    if not snippets or not _snippets_pass_pre_sandbox_security(snippets):
        return parsed

    has_code, sb_ok, _, sb_stdout = _run_sandbox_verification(snippets)
    stdout_exact = str(sb_stdout or "").strip()
    raw_lines = [l.strip() for l in stdout_exact.splitlines() if l.strip()]
    stdout_norm = " ".join(raw_lines) if len(raw_lines) > 1 else stdout_exact
    if has_code and sb_ok and stdout_norm and len(stdout_norm) <= 60 and len(raw_lines) <= 4:
        old_ans = str(parsed.get("dap_an_ngan", "")).strip()
        if old_ans != stdout_norm:
            print(
                f"   ⚡ [AUTO-SYNC SANDBOX] Đồng bộ dap_an_ngan: '{old_ans}' -> '{stdout_norm}' (stdout thực).",
                flush=True,
            )
            parsed = dict(parsed)
            parsed["dap_an_ngan"] = stdout_norm
    return parsed


def _build_prompt(state: AgentState) -> tuple[str, int]:
    ev = state["evidence_package"]
    loai = state["loai_cau_hoi"]
    bai_hoc = ev["bai_hoc"]
    muc_do = state.get("muc_do", "TH")
    schema_hint = _build_json_schema_hint(loai)
    # Chỉ nhúng mẫu cấu trúc JSON đã làm sạch cho TRUE_FALSE & ESSAY_CODE (cần thụt lề \n chuẩn), giúp MCQ/SHORT_ANSWER sinh siêu nhanh
    one_shot_block = (
        _format_one_shot_block(
            ev.get("exam_template", {}),
            bai_hoc=bai_hoc,
            sgk_chunks=ev.get("sgk_chunks", []),
            loai=loai,
        )
        if loai in ("TRUE_FALSE", "ESSAY_CODE") or (bai_hoc == "Bài 21" and loai == "SHORT_ANSWER")
        else ""
    )

    # Yêu cầu cú pháp trọng tâm ngay từ lần sinh đầu tiên (không chờ retry)
    lesson_mandatory_rule = ""
    if bai_hoc == "Bài 18":
        lesson_mandatory_rule = "- TRỌNG TÂM BÀI 18: Đề bài/phương án BẮT BUỘC nhắc tới `input()`, `int()`, `float()` hoặc `print()`.\n"
    elif bai_hoc in ("Bài 26", "Bài 27", "Bài 28"):
        lesson_mandatory_rule = f"- TRỌNG TÂM {bai_hoc.upper()}: Đoạn mã trong đề (hoặc `dap_an_mau`) BẮT BUỘC có định nghĩa hàm bằng từ khóa `def ten_ham(...):` và lời gọi hàm.\n"
    elif bai_hoc in ("Bài 24", "Bài 25"):
        lesson_mandatory_rule = f"- TRỌNG TÂM {bai_hoc.upper()}: Đề bài/phương án BẮT BUỘC có xâu kí tự cụ thể đặt trong dấu nháy `'...'` (hoặc `len(`, `find(`, `str`).\n"
    elif bai_hoc in ("Bài 22", "Bài 23"):
        lesson_mandatory_rule = f"- TRỌNG TÂM {bai_hoc.upper()}: Đề bài/phương án BẮT BUỘC có danh sách `list` dạng `[...]` (hoặc `append`).\n"
    elif bai_hoc == "Bài 19":
        lesson_mandatory_rule = "- TRỌNG TÂM BÀI 19: Đề bài/phương án BẮT BUỘC dùng `if`, `else`, `and`, `or`, `not` hoặc phép so sánh.\n"
    elif bai_hoc == "Bài 20":
        lesson_mandatory_rule = "- TRỌNG TÂM BÀI 20: Đề bài/phương án BẮT BUỘC dùng vòng lặp `for` hoặc hàm `range()`.\n"
    elif bai_hoc == "Bài 21":
        lesson_mandatory_rule = "- TRỌNG TÂM BÀI 21: Đề bài/phương án BẮT BUỘC dùng vòng lặp `while`.\n"
    elif bai_hoc in ("Bài 29", "Bài 30"):
        lesson_mandatory_rule = f"- TRỌNG TÂM {bai_hoc.upper()}: Đề bài/phương án BẮT BUỘC nhắc tới khái niệm lỗi (`lỗi cú pháp`, `ngoại lệ`, `lỗi logic`, `SyntaxError`, `TypeError`, `IndexError`, `ZeroDivisionError`, `NameError`, `kiểm thử`).\n"

    avoid_block = ""
    avoid_list = state.get("avoid_snippets") or []
    if avoid_list:
        compact_used = [re.sub(r"\s+", " ", str(s)).strip()[:85] for s in avoid_list[-5:] if str(s).strip()]
        if compact_used:
            avoid_block = (
                "\n### CÁC ĐOẠN MÃ / Ý ĐÃ DÙNG Ở CÂU TRƯỚC (BẮT BUỘC TẠO BÀI TOÁN KHÁC HẲN):\n"
                + "\n".join(f"- {u}" for u in compact_used)
                + "\n"
            )

    feedback_block = ""
    if state.get("feedback"):
        lesson_hint = ""
        if bai_hoc in ("Bài 26", "Bài 27", "Bài 28"):
            lesson_hint = f" LƯU Ý {bai_hoc.upper()}: BẮT BUỘC có định nghĩa hàm bằng từ khóa `def`."
        elif bai_hoc in ("Bài 24", "Bài 25"):
            lesson_hint = f" LƯU Ý {bai_hoc.upper()}: BẮT BUỘC có xâu kí tự cụ thể đặt trong dấu nháy '...' hoặc \"...\"."
        elif bai_hoc in ("Bài 22", "Bài 23"):
            lesson_hint = f" LƯU Ý {bai_hoc.upper()}: BẮT BUỘC dùng kiểu danh sách list với dấu ngoặc vuông `[...]`."
        elif bai_hoc == "Bài 19":
            lesson_hint = " LƯU Ý BÀI 19: Câu hỏi/mã nguồn PHẢI dùng biểu thức lôgic hoặc câu lệnh rẽ nhánh if / if-else."
        elif bai_hoc == "Bài 20":
            lesson_hint = " LƯU Ý BÀI 20: Câu hỏi/mã nguồn PHẢI dùng vòng lặp for và lệnh range()."
        feedback_block = (
            f"\n### PHẢN HỒI KIỂM ĐỊNH LẦN TRƯỚC (BẮT BUỘC SỬA TRIỆT ĐỂ):{lesson_hint}\n"
            f"{state['feedback']}\n"
        )

    rules_extra = {
        "MCQ": (
            "- Đặt 1 câu hỏi trắc nghiệm cụ thể kèm đoạn mã Python ngắn (nếu hỏi tính kết quả, BẮT BUỘC có đoạn mã đầy đủ và khởi tạo mọi biến).\n"
            "- 4 phương án A, B, C, D cụ thể (15-90 ký tự), duy nhất 1 đáp án đúng (nếu hỏi lệnh gán đúng, 3 phương án nhiễu phải sai cú pháp); CẤM phương án giữ chỗ ('Biểu thức A', 'Phương án 1', 'Tất cả đều đúng').\n"
            "- 'dap_an' chỉ ghi 1 chữ cái duy nhất: A, B, C hoặc D."
        ),
        "TRUE_FALSE": (
            "- 'cau_hoi_chung' PHẢI có câu dẫn + đoạn mã Python 3-5 dòng chạy được (xuống dòng bằng \\n và thụt lề 4 dấu cách, CẤM viết dính trên 1 dòng).\n"
            "- 4 mệnh đề a, b, c, d độc lập, bám sát mã nguồn, có đủ 'Đúng' và 'Sai'; mỗi ý có 'giai_thich' riêng biệt >= 25 ký tự."
        ),
        "SHORT_ANSWER": (
            "- BẮT BUỘC có đoạn mã Python 3-5 dòng chạy được (gán sẵn giá trị mọi biến, không dùng input(), xuống dòng \\n và thụt 4 dấu cách, chỉ dùng ĐÚNG 1 lệnh print() ở cuối chương trình) và hỏi kết quả in ra màn hình.\n"
            "- 'dap_an_ngan' là 1 giá trị số hoặc xâu ngắn duy nhất."
        ),
        "ESSAY_CODE": (
            "- BẮT BUỘC điền ĐỦ 5 khóa JSON: trich_dan_sgk, tinh_huong (>= 25 ký tự kèm dữ liệu cụ thể như A = [3, 8, 2, 5, 11]), yeu_cau_hoc_sinh, dap_an_mau, tieu_chi_cham_diem.\n"
            "- TUYỆT ĐỐI KHÔNG chép mã giải thuật (`for`, `while`, `def`, `return`, `tong = 0`) vào `tinh_huong` hay `yeu_cau_hoc_sinh` (chỉ ghi mô tả đề và dữ liệu đầu vào); đa dạng hóa bài toán (tìm max/min, đếm theo điều kiện, trung bình cộng, chia hết, xử lý xâu), tránh lặp 'tính tổng các số chẵn'.\n"
            "- 'dap_an_mau' gán trực tiếp dữ liệu từ HẠT GIỐNG ngay dòng đầu (KHÔNG dùng input()), dài 4-6 dòng Python lớp 10 xuống dòng rõ ràng, tên biến không dấu, chạy không lỗi.\n"
            "- KHÔNG dùng open(), class, lambda, try/except hay thư viện ngoài."
        ),
    }.get(loai, "")

    prompt_text = (
        f"NHIỆM VỤ: Soạn ĐÚNG 1 câu hỏi MỚI môn Tin học 10 (Chủ đề F - Python, SGK Kết nối tri thức) "
        f"cho {bai_hoc}, dạng {loai}, mức độ {muc_do}.\n\n"
        f"{ev['formatted_context']}\n"
        f"{one_shot_block}"
        f"{avoid_block}"
        f"{feedback_block}\n"
        f"### QUY TẮC BẮT BUỘC:\n"
        f"{lesson_mandatory_rule}"
        f"- 100% nội dung thuộc {bai_hoc} (Python lớp 10), viết 100% tiếng Việt chuẩn. Cấm HTML/CSS/SQL/open()/thư viện ngoài.\n"
        f"- BẮT BUỘC tự viết đoạn mã Python MỚI dùng đúng tên biến và số liệu từ mục HẠT GIỐNG DỮ LIỆU MỚI ở trên.\n"
        f"- Thân câu hỏi ngắn gọn đúng chuẩn đề thi (không chép 'BÀI ...', 'Hoạt động 1/2', 'Luyện tập', 'Vận dụng' từ SGK). Mã nhiều dòng PHẢI xuống dòng `\\n` và thụt lề 4 dấu cách, CẤM viết dính 1 dòng.\n"
        f"- Viết 'giai_thich' bám sát DUY NHẤT các biến/lệnh có trong đề. Trường 'trich_dan_sgk' chép NGUYÊN VĂN 1 câu từ BẰNG CHỨNG SGK.\n"
        f"{rules_extra}\n"
        f"- CHỈ xuất DUY NHẤT 1 JSON hợp lệ đúng cấu trúc sau (không kèm chữ ngoài JSON):\n"
        f"{schema_hint}"
    )

    tokens = estimate_tokens(prompt_text)
    if tokens >= MAX_PROMPT_TOKENS:
        overflow_chars = int((tokens - (MAX_PROMPT_TOKENS - 60)) * 3.2)
        ctx = ev["formatted_context"]
        seed_marker = "\n\n### HẠT GIỐNG DỮ LIỆU MỚI"
        if seed_marker in ctx:
            body_part, seed_part = ctx.split(seed_marker, 1)
            trimmed_body = body_part[: max(300, len(body_part) - overflow_chars)].rstrip() + "..."
            trimmed_ctx = trimmed_body + seed_marker + seed_part
        else:
            trimmed_ctx = ctx[: max(420, len(ctx) - overflow_chars)].rstrip() + "..."
        prompt_text = prompt_text.replace(ctx, trimmed_ctx)
        tokens = estimate_tokens(prompt_text)

    return prompt_text, tokens


def _auto_sync_mcq_answer_with_sandbox(parsed: dict) -> dict:
    """
    Với câu MCQ có đoạn mã Python chạy trên Sandbox in ra stdout ngắn hợp lệ (VD: 14):
      - Nếu 1 trong 4 phương án đã khớp stdout mà dap_an trỏ sai -> cập nhật dap_an sang phương án đó.
      - Nếu chưa phương án nào chứa stdout và dap_an hợp lệ (A/B/C/D) -> gán stdout vào phương án dap_an
        (chỉ gán khi không trùng 3 phương án còn lại), giúp đúng 100% phép tính ngay lượt đầu.
    """
    if not isinstance(parsed, dict) or not parsed:
        return parsed
    cau_hoi_low = str(parsed.get("cau_hoi", "")).lower()
    if any(cue in cau_hoi_low for cue in _NON_OUTPUT_QUESTION_CUES):
        return parsed
    if not any(cue in cau_hoi_low for cue in _OUTPUT_QUESTION_CUES):
        return parsed

    snippets = _extract_executable_python_snippets(parsed, "MCQ")
    if not snippets or not _snippets_pass_pre_sandbox_security(snippets):
        return parsed

    has_code, sb_ok, _, sb_stdout = _run_sandbox_verification(snippets)
    stdout_clean = str(sb_stdout or "").strip()
    if not (has_code and sb_ok and stdout_clean and len(stdout_clean) <= 40 and "\n" not in stdout_clean):
        return parsed

    opt_keys = ("A", "B", "C", "D")
    opts = {k: str(parsed.get(k, "")).strip() for k in opt_keys}
    if not all(opts.values()):
        return parsed

    stdout_low = stdout_clean.lower()
    norm_opts = {k: v.strip("'\"").strip().lower() for k, v in opts.items()}
    dap_an = str(parsed.get("dap_an", "")).strip().upper()

    # Kiểm tra đã có phương án nào khớp stdout chưa
    matched_key = next((k for k in opt_keys if norm_opts[k] == stdout_low), None)
    if matched_key:
        if dap_an != matched_key:
            print(
                f"   ⚡ [AUTO-SYNC MCQ] Chuyển dap_an: '{dap_an}' -> '{matched_key}' (khớp stdout='{stdout_clean}').",
                flush=True,
            )
            updated = dict(parsed)
            updated["dap_an"] = matched_key
            return updated
        return parsed

    # Chưa phương án nào chứa stdout -> gán stdout vào phương án dap_an đang trỏ tới (không trùng 3 phương án kia)
    if dap_an in opt_keys:
        other_vals = {norm_opts[k] for k in opt_keys if k != dap_an}
        if stdout_low not in other_vals:
            print(
                f"   ⚡ [AUTO-SYNC MCQ] Gán phương án {dap_an}: '{opts[dap_an]}' -> '{stdout_clean}' (stdout thực).",
                flush=True,
            )
            updated = dict(parsed)
            updated[dap_an] = stdout_clean
            return updated
    return parsed


def _auto_ground_question_json(parsed: dict, loai: str, evidence_package: dict) -> dict:
    """
    Chuẩn hóa hậu xử lý tất định (Deterministic Auto-Grounding) trước khi chạy validate_question:
      (a) Nếu dap_an_mau là list Python -> tự động nối thành chuỗi code sạch bằng '\\n'.
      (b) Nếu trich_dan_sgk rỗng hoặc độ trùng từ vựng với sgk_chunks < 45%, tự động trích câu
          đầu tiên hợp lệ từ evidence_package['sgk_chunks'] gán vào trich_dan_sgk.
      (c) Với SHORT_ANSWER / MCQ có mã Python chạy không lỗi trên Sandbox và trả về stdout ngắn hợp lệ,
          tự động đồng bộ đáp án đúng theo stdout thực tế.
    """
    if not isinstance(parsed, dict) or not parsed:
        return parsed

    result = dict(parsed)

    # (0) Cắt sạch các câu gợi ý/ví dụ/chú ý thừa từ SGK ở đầu đề bài (VD: 'Gợi ý: Công thức Heron...')
    for stem_key in ("cau_hoi", "cau_hoi_chung", "tinh_huong", "yeu_cau_hoc_sinh"):
        if stem_key in result and isinstance(result[stem_key], str):
            result[stem_key] = _strip_sgk_hint_prefix(result[stem_key])

    # (a) Chuẩn hóa dap_an_mau & ánh xạ khóa cho ESSAY_CODE (chống sót khóa do biến thể tên trường của 3B)
    if isinstance(result.get("dap_an_mau"), list):
        result["dap_an_mau"] = _normalize_code_mau(result["dap_an_mau"])
    if loai == "ESSAY_CODE":
        th = str(result.get("tinh_huong", "")).strip()
        yc = str(result.get("yeu_cau_hoc_sinh", "")).strip()
        code_cur = str(result.get("dap_an_mau", ""))

        if len(th) < 20:
            for alias in ("de_bai", "cau_hoi", "mo_ta", "bai_toan"):
                cand = _strip_sgk_hint_prefix(str(result.get(alias, "")).strip())
                if len(cand) >= 20:
                    th = cand
                    result["tinh_huong"] = th
                    break

        # Cắt bỏ dòng mở đầu lặp hạt giống kiểu "Cho hai số nguyên m = ..." khi bài toán thực tế yêu cầu nhập xâu từ bàn phím
        combined_essay_low = f"{th}\n{yc}\n{code_cur}".lower()
        is_string_input_task = (
            any(k in combined_essay_low for k in ("xâu", "chuỗi", "kí tự", "ký tự"))
            and any(k in combined_essay_low for k in ("nhập", "bàn phím", "input("))
        )
        if is_string_input_task and re.match(r"^cho\s+hai\s+số\s+nguyên\b", th, re.IGNORECASE):
            th_stripped = re.sub(r"^cho\s+hai\s+số\s+nguyên[^\n.]*(?:\.\s*|\n+)", "", th, flags=re.IGNORECASE).strip()
            th = th_stripped
            result["tinh_huong"] = th

        # Chuẩn hóa chống nối ghép 2 đề bài và tạo trường cau_hoi_day_du sạch
        th_has_task = bool(re.search(r"\b(?:viết\s+hàm|viết\s+chương\s+trình)\b", th, re.IGNORECASE))
        yc_has_task = bool(re.search(r"\b(?:viết\s+hàm|viết\s+chương\s+trình)\b", yc, re.IGNORECASE))
        yc_has_data = bool(re.search(r"(\[[^\]]+\]|['\"][^'\"]+['\"]|\b[A-Za-z_]\w*\s*=\s*\S+|nhập\s+(?:từ\s+bàn\s+phím|một|xâu|chuỗi|số))", yc, re.IGNORECASE))

        if th_has_task:
            # tinh_huong đã chứa yêu cầu viết hàm/chương trình -> chỉ dùng tinh_huong làm đề đầy đủ, không nối lặp yeu_cau_hoc_sinh
            result["tinh_huong"] = th
            result["cau_hoi_day_du"] = th
            if yc_has_task or len(yc) < 10:
                result["yeu_cau_hoc_sinh"] = "Trình bày mã nguồn Python hoàn chỉnh và kiểm tra kết quả in ra màn hình."
        elif yc_has_task and yc_has_data and len(yc) >= 35 and (
            len(th) < 20
            or re.match(r"^cho\s+hai\s+số\s+nguyên\b", th, re.IGNORECASE)
            or th.lower().rstrip(".") in yc.lower()
        ):
            # yeu_cau_hoc_sinh đã nêu đầy đủ bài toán & dữ liệu đầu vào -> bỏ tinh_huong dư thừa
            result["tinh_huong"] = yc
            result["cau_hoi_day_du"] = yc
            result["yeu_cau_hoc_sinh"] = "Trình bày mã nguồn Python hoàn chỉnh và kiểm tra kết quả in ra màn hình."
        else:
            if len(th) < 20 and len(yc) >= 35:
                result["tinh_huong"] = yc
                result["yeu_cau_hoc_sinh"] = "Trình bày mã nguồn Python hoàn chỉnh và kiểm tra kết quả in ra màn hình."
                result["cau_hoi_day_du"] = yc
            elif len(th) >= 20 and len(yc) < 10 and code_cur.strip():
                result["yeu_cau_hoc_sinh"] = "Trình bày mã nguồn Python hoàn chỉnh và kiểm tra kết quả in ra màn hình."
                result["cau_hoi_day_du"] = th
            else:
                result["cau_hoi_day_du"] = f"{th} {yc}".strip()

        # Nếu tình huống/yêu cầu nhắc đến danh sách nhưng quên ghi dữ liệu cụ thể -> CHỈ chép đúng dòng dữ liệu đầu vào kiểu A = [...] (tuyệt đối không chép code giải thuật)
        th_cur = str(result.get("tinh_huong", "")).strip()
        yc_cur = str(result.get("yeu_cau_hoc_sinh", "")).strip()
        if any(k in (th_cur + " " + yc_cur).lower() for k in ("mảng", "danh sách", "list")) and "[" not in (th_cur + yc_cur):
            m_list = re.search(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(\[[^\]]+\])", code_cur, re.MULTILINE)
            if m_list:
                result["tinh_huong"] = f"{th_cur.rstrip('.')} (dữ liệu đầu vào: {m_list.group(1)} = {m_list.group(2)})."
                result["cau_hoi_day_du"] = result["tinh_huong"] if re.search(r"\b(?:viết\s+hàm|viết\s+chương\s+trình)\b", result["tinh_huong"], re.IGNORECASE) else f"{result['tinh_huong']} {yc_cur}".strip()

    # (b) Deterministic Auto-Grounding cho trường trich_dan_sgk
    if isinstance(evidence_package, dict) and evidence_package.get("sgk_chunks"):
        trich_dan = str(result.get("trich_dan_sgk", "")).strip()
        overlap = _compute_sgk_citation_overlap(trich_dan, evidence_package)
        if len(trich_dan) < 15 or overlap < 0.45:
            verbatim_list = _extract_verbatim_sgk_sentences(evidence_package, max_sentences=1)
            if verbatim_list:
                result["trich_dan_sgk"] = verbatim_list[0]
                print(
                    f"   ⚡ [AUTO-GROUNDING SGK] Gắn trích dẫn nguyên văn từ sgk_chunks[0] (overlap cũ={overlap:.0%}).",
                    flush=True,
                )

    # (c) Đồng bộ đáp án thực tế từ Sandbox cho SHORT_ANSWER và MCQ
    if loai == "SHORT_ANSWER":
        result = _auto_sync_short_answer_with_sandbox(result)
    elif loai == "MCQ":
        result = _auto_sync_mcq_answer_with_sandbox(result)

    return result


# ==============================================================================
# CÁC NODE LANGGRAPH (TUẦN TỰ: RETRIEVE -> GENERATE -> VALIDATE -> RETRY<=2)
# ==============================================================================

def _resolve_chi_bao_nlc(ev: dict | None, bai_hoc: str, loai: str) -> tuple[list[str], list[dict]]:
    """Trả về (danh_sach_ma_NLc, danh_sach_chi_tiet_NLc) tương ứng bài học 16–32 và dạng câu hỏi."""
    indicators = list((ev or {}).get("nlc_indicators") or [])
    if not indicators:
        try:
            norm_bh = normalize_lesson_name(bai_hoc)
        except Exception:
            norm_bh = bai_hoc
        indicators, _ = _get_nlc_and_scoring(norm_bh, loai)
    codes = [str(x.get("ma", "")).strip() for x in indicators if isinstance(x, dict) and x.get("ma")]
    return codes, indicators


def retrieve_node(state: AgentState) -> dict:
    bai_hoc = state["bai_hoc"]
    loai = state["loai_cau_hoi"].strip().upper()
    muc_do = state.get("muc_do", "TH")
    chi_tiet = state.get("chu_de_chi_tiet", "")

    # Nếu đã tiền truy xuất ở Pha 1 (Exam Assembler), bỏ qua gọi ChromaDB/Embedding để giữ sạch 4GB VRAM
    pre_pkg = state.get("evidence_package")
    if isinstance(pre_pkg, dict) and pre_pkg.get("sgk_chunks") and pre_pkg.get("formatted_context"):
        resolved_lesson = pre_pkg.get("bai_hoc", bai_hoc)
        nlc_codes, nlc_objs = _resolve_chi_bao_nlc(pre_pkg, resolved_lesson, loai)
        if not pre_pkg.get("nlc_indicators") and nlc_objs:
            pre_pkg = dict(pre_pkg, nlc_indicators=nlc_objs)
        print(
            f"\n[NODE 1 - RETRIEVE] Dùng ngữ cảnh tiền truy xuất {resolved_lesson} "
            f"| Dạng: {loai} | Mức độ: {muc_do} | NLc: {','.join(nlc_codes) or 'N/A'} (~{pre_pkg.get('estimated_context_tokens', 0)} ctx tokens, 0ms embed)",
            flush=True,
        )
        return {
            "bai_hoc": resolved_lesson,
            "loai_cau_hoi": loai,
            "chi_bao_NLc": nlc_codes,
            "evidence_package": pre_pkg,
        }

    print(f"\n[NODE 1 - RETRIEVE] Khóa cứng {bai_hoc} | Dạng: {loai} | Mức độ: {muc_do}", flush=True)
    pkg = retrieve_evidence_package(
        bai_hoc=bai_hoc,
        loai_cau_hoi=loai,
        chu_de_chi_tiet=chi_tiet,
        muc_do=muc_do,
        max_context_tokens=600,
    )
    nlc_codes, _ = _resolve_chi_bao_nlc(pkg, pkg["bai_hoc"], loai)
    print(
        f"   -> Truy xuất {len(pkg['sgk_chunks'])} chunks SGK ({pkg['bai_hoc']}), "
        f"{len(pkg['glossary_terms'])} thuật ngữ chuẩn, NLc: {','.join(nlc_codes) or 'N/A'} "
        f"(~{pkg['estimated_context_tokens']} context tokens).",
        flush=True,
    )
    return {
        "bai_hoc": pkg["bai_hoc"],
        "loai_cau_hoi": loai,
        "chi_bao_NLc": nlc_codes,
        "evidence_package": pkg,
    }


# ==============================================================================
# NEURO-SYMBOLIC: PROMPT DIỄN ĐẠT SƯ PHẠM + HỢP NHẤT AN TOÀN VỚI KHUNG SANDBOX
# ==============================================================================

def _build_neuro_symbolic_prompt(skeleton: dict, ev: dict, loai: str, muc_do: str) -> tuple[str, int]:
    """
    Dựng prompt siêu gọn (~450-600 tokens) cho llama3.2_tinhoc10:
      - Đưa khung câu hỏi & đáp án đã kiểm chứng toán học/Sandbox từ symbolic_engine.
      - Đưa bằng chứng SGK từ ChromaDB v2.
      - Yêu cầu LLM chỉ diễn đạt giải thích sư phạm tự nhiên và trích dẫn nguyên văn SGK.
    """
    bai_hoc = ev.get("bai_hoc", skeleton.get("bai_hoc", "Bài 19"))
    sgk_chunks = ev.get("sgk_chunks") or []
    sgk_lines = []
    for ch in sgk_chunks[:2]:
        txt = re.sub(r"\s+", " ", str(ch.get("content", "")).strip())[:260]
        if txt:
            sgk_lines.append(f"- [SGK {ch.get('bai_hoc', bai_hoc)}, tr.{ch.get('trang', '')}]: {txt}")
    sgk_block = "\n".join(sgk_lines) if sgk_lines else "- (Theo SGK Tin học 10 Kết nối tri thức)"

    q_skel = skeleton.get("question_json", {})
    if loai == "MCQ":
        skel_summary = (
            f"Câu hỏi: {q_skel.get('cau_hoi', '')}\n"
            f"A: {q_skel.get('A', '')} | B: {q_skel.get('B', '')} | C: {q_skel.get('C', '')} | D: {q_skel.get('D', '')}\n"
            f"Đáp án đúng đã kiểm chứng: {q_skel.get('dap_an', '')}"
        )
        schema_out = (
            '{"giai_thich": "Giải thích ngắn gọn 1-2 câu tiếng Việt bám sát đúng biến/lệnh và đáp án trên", '
            '"trich_dan_sgk": "Chép nguyên văn 1 câu từ BẰNG CHỨNG SGK ở trên"}'
        )
    elif loai == "SHORT_ANSWER":
        skel_summary = (
            f"Câu hỏi: {q_skel.get('cau_hoi', '')}\n"
            f"Đáp án chuẩn Sandbox: {q_skel.get('dap_an_ngan', '')}"
        )
        schema_out = (
            '{"giai_thich": "Giải thích từng bước ngắn gọn vì sao chương trình in ra đúng đáp án trên", '
            '"trich_dan_sgk": "Chép nguyên văn 1 câu từ BẰNG CHỨNG SGK ở trên"}'
        )
    elif loai == "TRUE_FALSE":
        lines_tf = [f"Đề chung: {q_skel.get('cau_hoi_chung', '')}"]
        for k in ("a", "b", "c", "d"):
            it = q_skel.get(k) or {}
            lines_tf.append(f"{k}) {it.get('menh_de', '')} -> [{it.get('dap_an', '')}]")
        skel_summary = "\n".join(lines_tf)
        schema_out = (
            '{"giai_thich_a": "Giải thích ý a", "giai_thich_b": "Giải thích ý b", '
            '"giai_thich_c": "Giải thích ý c", "giai_thich_d": "Giải thích ý d", '
            '"trich_dan_sgk": "Chép nguyên văn 1 câu từ BẰNG CHỨNG SGK ở trên"}'
        )
    else:  # ESSAY_CODE
        skel_summary = (
            f"Tình huống: {q_skel.get('tinh_huong', '')}\n"
            f"Yêu cầu: {q_skel.get('yeu_cau_hoc_sinh', '')}"
        )
        schema_out = (
            '{"tinh_huong_tu_nhien": "Viết lại tình huống mượt mà hơn nhưng GIỮ NGUYÊN 100% số liệu/danh sách/xâu đầu vào, không lộ code giải", '
            '"trich_dan_sgk": "Chép nguyên văn 1 câu từ BẰNG CHỨNG SGK ở trên"}'
        )

    prompt = (
        f"VAI TRÒ: Trợ lý biên tập sư phạm Tin học 10 KNTT ({bai_hoc} - {loai} - {muc_do}).\n"
        f"### BẰNG CHỨNG SGK:\n{sgk_block}\n\n"
        f"### KHUNG CÂU HỎI ĐÃ KIỂM CHỨNG TOÁN HỌC & SANDBOX (KHÔNG ĐỔI CODE/ĐÁP ÁN):\n{skel_summary}\n\n"
        f"### YÊU CẦU:\n"
        f"- Viết lời giải thích tự nhiên, chuẩn thuật ngữ SGK, bám sát DUY NHẤT các biến/lệnh có trong khung.\n"
        f"- Trường trich_dan_sgk chép nguyên văn 1 câu từ BẰNG CHỨNG SGK ở trên.\n"
        f"- CHỈ xuất DUY NHẤT 1 JSON hợp lệ đúng dạng sau:\n{schema_out}"
    )
    return prompt, estimate_tokens(prompt)


def _ground_sgk_citation_fast(q: dict, ev: dict) -> dict:
    """Gắn trích dẫn nguyên văn từ sgk_chunks (thuần Python 0ms, không gọi lại Sandbox)."""
    out = dict(q)
    if isinstance(ev, dict) and ev.get("sgk_chunks"):
        trich_dan = _clean_sgk_citation(str(out.get("trich_dan_sgk", "")).strip())
        overlap = _compute_sgk_citation_overlap(trich_dan, ev)
        if len(trich_dan) < 15 or overlap < 0.45:
            verbatim_list = _extract_verbatim_sgk_sentences(ev, max_sentences=1)
            if verbatim_list:
                trich_dan = _clean_sgk_citation(verbatim_list[0])
        out["trich_dan_sgk"] = trich_dan
    else:
        out["trich_dan_sgk"] = _clean_sgk_citation(out.get("trich_dan_sgk", ""))
    return out


def _merge_symbolic_and_neural(
    skeleton: dict,
    neural_parsed: dict,
    loai: str,
    ev: dict,
) -> dict:
    """
    Hợp nhất khung Symbolic (đã kiểm chứng 100% toán học/Sandbox) với diễn đạt sư phạm từ LLM:
      - Luôn giữ nguyên 100% mã nguồn Python, phương án, đáp án đúng và rubric từ khung Symbolic.
      - KHÓA CHUẨN 100% lời giải thích từ dữ liệu thật (verified_explanation và verified_tf_explanations),
        triệt tiêu 100% hiện tượng LLM 3B tính nhẩm sai trong lời giải thích.
      - Làm sạch triệt để trường trich_dan_sgk (cắt sạch prompt leaks).
    """
    base_q = copy.deepcopy(skeleton.get("question_json", {}))
    neural_cite = _clean_sgk_citation(str((neural_parsed or {}).get("trich_dan_sgk", "")).strip())
    if neural_cite:
        base_q["trich_dan_sgk"] = neural_cite
    base_q = _ground_sgk_citation_fast(base_q, ev)
    base_q["trich_dan_sgk"] = _clean_sgk_citation(base_q.get("trich_dan_sgk", ""))

    verified_exp = str(skeleton.get("verified_explanation") or base_q.get("giai_thich", "")).strip()
    verified_tf = skeleton.get("verified_tf_explanations") or {}
    if not verified_tf and loai == "TRUE_FALSE":
        verified_tf = {
            k: str(base_q.get(k, {}).get("giai_thich", "")).strip()
            for k in ("a", "b", "c", "d")
            if isinstance(base_q.get(k), dict)
        }

    merged = copy.deepcopy(base_q)

    # 1. Khóa chuẩn 100% lời giải thích từ dữ liệu thật (cấm tuyệt đối LLM 3B tự ý tính nhẩm sai)
    if loai in ("MCQ", "SHORT_ANSWER"):
        merged["giai_thich"] = verified_exp if verified_exp else str(base_q.get("giai_thich", "")).strip()
    elif loai == "TRUE_FALSE":
        for k in ("a", "b", "c", "d"):
            if isinstance(merged.get(k), dict):
                merged[k]["giai_thich"] = verified_tf.get(k) or str(base_q.get(k, {}).get("giai_thich", "")).strip()
    elif loai == "ESSAY_CODE":
        if isinstance(neural_parsed, dict):
            th_llm = _strip_sgk_hint_prefix(str(neural_parsed.get("tinh_huong_tu_nhien", "")).strip())
            orig_th = str(base_q.get("tinh_huong", ""))
            orig_lists = re.findall(r"\[[^\]]+\]", orig_th)
            orig_strs = re.findall(r"'[^']+'", orig_th)
            orig_nums = re.findall(r"\b\d+\b", orig_th)
            if (
                len(th_llm) >= 25
                and all(lst in th_llm for lst in orig_lists)
                and all(st in th_llm for st in orig_strs)
                and all(num in th_llm for num in orig_nums)
            ):
                merged["tinh_huong"] = th_llm
        merged["giai_thich"] = verified_exp if verified_exp else str(base_q.get("giai_thich", "")).strip()

    merged["trich_dan_sgk"] = _clean_sgk_citation(merged.get("trich_dan_sgk", ""))
    return merged


def _invoke_llm_routed(
    prompt_text: str,
    llm_config: dict | None,
    *,
    temperature: float,
    num_predict: int,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
) -> tuple[str, str, bool, str]:
    """
    Bộ định tuyến thống nhất Local Ollama <-> Cloud API (OpenAI-compatible).
    Trả về: (raw_text, provider_used, used_local_fallback, llm_backend_used).
    """
    cfg = normalize_llm_config(llm_config)
    if cfg["backend"] == "cloud":
        try:
            raw_text = _call_cloud_openai_compatible(
                system_prompt=system_prompt,
                user_prompt=prompt_text,
                llm_config=cfg,
                temperature=temperature,
                max_tokens=None,
                timeout_sec=CLOUD_API_TIMEOUT_SEC,
            )
            return raw_text, "cloud_openai_compatible", False, get_llm_backend_label(cfg)
        except _CloudAPIError as cloud_err:
            safe_msg = _sanitize_secret(str(cloud_err), cfg.get("api_key", ""))
            # Nếu chưa bật fallback_local -> ném lỗi tiếng Việt rõ nghĩa (ẩn key). Khi bật fallback_local=True, chuyển mượt về Local Ollama kể cả HTTP 400/401/403/404/429/5xx.
            if not cfg.get("fallback_local", False):
                raise RuntimeError(safe_msg) from None
            print(
                f"   ⚠️ {safe_msg} -> tự động chuyển về Local Ollama ({MODEL_NAME})...",
                flush=True,
            )
            raw_local = call_ollama_json(
                prompt_text,
                temperature=temperature,
                num_predict=num_predict,
                num_ctx=DEFAULT_OLLAMA_NUM_CTX,
            )
            return (
                raw_local,
                "local_ollama_fallback",
                True,
                f"{get_llm_backend_label(cfg)} (Fallback Local Ollama: {MODEL_NAME})",
            )

    raw_text = call_ollama_json(
        prompt_text,
        temperature=temperature,
        num_predict=num_predict,
        num_ctx=DEFAULT_OLLAMA_NUM_CTX,
    )
    return raw_text, "local_ollama", False, get_llm_backend_label(cfg)


def generate_node(state: AgentState) -> dict:
    attempt_no = state["retry_count"] + 1
    loai = state["loai_cau_hoi"]
    ev = state.get("evidence_package", {})
    bai_hoc = ev.get("bai_hoc", state["bai_hoc"])
    muc_do = state.get("muc_do", "TH")
    llm_cfg = normalize_llm_config(state.get("llm_config"))

    # KIẾN TRÚC NEURO-SYMBOLIC (PROGRAM-AIDED QUESTION GENERATION)
    if state.get("use_neuro_symbolic", USE_NEURO_SYMBOLIC):
        skeleton = state.get("symbolic_skeleton")
        if not isinstance(skeleton, dict) or not skeleton.get("question_json"):
            used_set = set(state.get("used_blueprint_ids") or [])
            recent_set = set(state.get("recent_blueprint_ids") or [])
            skeleton = build_verified_skeleton(
                bai_hoc=bai_hoc,
                loai_cau_hoi=loai,
                muc_do=muc_do,
                used_blueprint_ids=used_set,
                recent_blueprint_ids=recent_set,
                chu_de_chi_tiet=state.get("chu_de_chi_tiet", ""),
            )
        prompt_text, prompt_tokens = _build_neuro_symbolic_prompt(skeleton, ev, loai, muc_do)
        max_pred = NEURAL_POLISH_NUM_PREDICT.get(loai, 140)
        print(
            f"[NODE 2 - NEURO-SYMBOLIC] [{get_llm_backend_label(llm_cfg)}] Blueprint={skeleton['blueprint_id']} | "
            f"Lần {attempt_no}/{MAX_RETRIES + 1} (prompt ~{prompt_tokens} tokens, num_predict={max_pred})...",
            flush=True,
        )
        neural_parsed: dict = {}
        provider_used = "local_ollama" if llm_cfg["backend"] == "ollama" else "cloud_openai_compatible"
        used_fallback = bool(state.get("used_local_fallback", False))
        backend_used = get_llm_backend_label(llm_cfg)
        try:
            raw_text, provider_used, fb_now, backend_used = _invoke_llm_routed(
                prompt_text,
                llm_cfg,
                temperature=0.15,
                num_predict=max_pred,
                system_prompt=DEFAULT_SYSTEM_PROMPT,
            )
            used_fallback = used_fallback or fb_now
            neural_parsed = _extract_json_object(raw_text)
        except SSRFBlockedError:
            raise
        except RuntimeError:
            if llm_cfg["backend"] == "cloud" and not llm_cfg.get("fallback_local", False):
                raise
            provider_used = "deterministic_offline"
            if llm_cfg["backend"] == "cloud":
                used_fallback = True
                backend_used = f"{get_llm_backend_label(llm_cfg)} (Fallback Local Symbolic)"
            print("   ⚠️ Ollama phản hồi lỗi -> dùng nguyên khung Symbolic + trích dẫn SGK.", flush=True)
        except Exception as e:
            if llm_cfg["backend"] == "cloud" and not llm_cfg.get("fallback_local", False):
                raise RuntimeError(_sanitize_secret(str(e), llm_cfg.get("api_key", ""))) from None
            provider_used = "deterministic_offline"
            if llm_cfg["backend"] == "cloud":
                used_fallback = True
                backend_used = f"{get_llm_backend_label(llm_cfg)} (Fallback Local Symbolic)"
            print(f"   ⚠️ Ollama phản hồi lỗi ({e}) -> dùng nguyên khung Symbolic + trích dẫn SGK.", flush=True)

        merged_q = _merge_symbolic_and_neural(skeleton, neural_parsed, loai, ev)
        final_lesson = skeleton.get("bai_hoc", bai_hoc)
        nlc_codes, nlc_objs = _resolve_chi_bao_nlc(ev if final_lesson == bai_hoc else None, final_lesson, loai)
        ev_updated = dict(ev)
        ev_updated["bai_hoc"] = final_lesson
        if nlc_objs:
            ev_updated["nlc_indicators"] = nlc_objs
        return {
            "bai_hoc": final_lesson,
            "chi_bao_NLc": nlc_codes,
            "evidence_package": ev_updated,
            "question_json": merged_q,
            "blueprint_id": skeleton.get("blueprint_id", ""),
            "symbolic_skeleton": skeleton,
            "prompt_tokens": prompt_tokens,
            "inference_provider": provider_used,
            "used_local_fallback": used_fallback,
            "llm_backend_used": backend_used,
        }

    # Chế độ thuần Neural cũ (dự phòng khi tắt USE_NEURO_SYMBOLIC)
    prompt_text, prompt_tokens = _build_prompt(state)
    temp = min(0.35, 0.15 + 0.08 * state["retry_count"])
    max_pred = ADAPTIVE_NUM_PREDICT.get(loai, DEFAULT_NUM_PREDICT)
    print(
        f"[NODE 2 - GENERATE] [{get_llm_backend_label(llm_cfg)}] Lần {attempt_no}/{MAX_RETRIES + 1} "
        f"(prompt ~{prompt_tokens} tokens, num_predict={max_pred}, temp={temp:.2f})...",
        flush=True,
    )

    try:
        raw_text, provider_used, fb_now, backend_used = _invoke_llm_routed(
            prompt_text,
            llm_cfg,
            temperature=temp,
            num_predict=max_pred,
            system_prompt=DEFAULT_SYSTEM_PROMPT,
        )
        parsed = _extract_json_object(raw_text)
        if not parsed:
            print("   ⚠️ Không trích xuất được JSON hợp lệ từ phản hồi LLM.", flush=True)
        else:
            parsed = _auto_ground_question_json(parsed, loai, state.get("evidence_package", {}))
        return {
            "question_json": parsed,
            "prompt_tokens": prompt_tokens,
            "inference_provider": provider_used,
            "used_local_fallback": bool(state.get("used_local_fallback", False)) or fb_now,
            "llm_backend_used": backend_used,
        }
    except SSRFBlockedError:
        raise
    except RuntimeError:
        if llm_cfg["backend"] == "cloud" and not llm_cfg.get("fallback_local", False):
            raise
        return {
            "question_json": {},
            "prompt_tokens": prompt_tokens,
            "inference_provider": "local_ollama_error",
            "used_local_fallback": bool(state.get("used_local_fallback", False)) or (llm_cfg["backend"] == "cloud"),
            "llm_backend_used": get_llm_backend_label(llm_cfg),
        }
    except Exception as e:
        safe_err = _sanitize_secret(str(e), llm_cfg.get("api_key", ""))
        if llm_cfg["backend"] == "cloud" and not llm_cfg.get("fallback_local", False):
            raise RuntimeError(safe_err) from None
        print(f"   ❌ Lỗi gọi Ollama: {safe_err}", flush=True)
        return {
            "question_json": {},
            "prompt_tokens": prompt_tokens,
            "inference_provider": "local_ollama_error",
            "used_local_fallback": bool(state.get("used_local_fallback", False)) or (llm_cfg["backend"] == "cloud"),
            "llm_backend_used": get_llm_backend_label(llm_cfg),
        }


def validate_node(state: AgentState) -> dict:
    q = state.get("question_json", {})
    loai = state["loai_cau_hoi"]
    ev = state["evidence_package"]
    muc_do = state.get("muc_do", "TH")

    result = validate_question(q, loai, ev, muc_do=muc_do)
    # Neuro-Symbolic Guard: nếu phần diễn đạt LLM gây rớt Hard Gate -> khôi phục ngay khung Symbolic + trích dẫn SGK chuẩn (0 retry)
    if not result.get("is_pass") and state.get("use_neuro_symbolic", USE_NEURO_SYMBOLIC):
        skeleton = state.get("symbolic_skeleton")
        if isinstance(skeleton, dict) and skeleton.get("question_json"):
            fallback_q = copy.deepcopy(skeleton["question_json"])
            fallback_q["trich_dan_sgk"] = q.get("trich_dan_sgk", "")
            fallback_q = _ground_sgk_citation_fast(fallback_q, ev)
            fb_res = validate_question(fallback_q, loai, ev, muc_do=muc_do)
            if fb_res.get("is_pass"):
                print(
                    "   🛡️ [NEURO-SYMBOLIC GUARD] Khôi phục khung Symbolic đã kiểm chứng + trích dẫn SGK -> PASS lượt đầu!",
                    flush=True,
                )
                q = fallback_q
                result = fb_res

    score = float(result.get("diem_chat_luong", 0.0))
    xep_loai = result.get("xep_loai", "KHÔNG ĐẠT")
    is_pass = bool(result.get("is_pass", False))
    sb_ok = bool(result.get("sandbox_verified", False))
    rubric9 = result.get("rubric_9_criteria", {})
    r9_cnt = rubric9.get("so_tieu_chi_dat", 0)

    print(
        f"[NODE 3 - VALIDATE] Tầng 1: {'PASS' if result['tier1']['passed'] else 'FAIL'} | "
        f"Sandbox: {'OK' if sb_ok else 'N/A hoặc Lỗi'} | "
        f"Tầng 2: {xep_loai} ({score:.3f}/1.0) | Rubric 9TC: {r9_cnt}/9"
    )
    if not is_pass:
        print(f"   -> Phản hồi sửa: {result['feedback'][:240]}")

    best_q = state.get("best_question_json") or {}
    best_val = state.get("best_validation") or result
    best_score = float(state.get("best_score", -1.0))
    if q and (score > best_score or not best_q):
        best_q = q
        best_val = result
        best_score = score

    next_retry = state["retry_count"] if is_pass else state["retry_count"] + 1
    return {
        "question_json": q,
        "validation_result": result,
        "rubric_9_criteria": rubric9,
        "is_pass": is_pass,
        "feedback": result.get("feedback", ""),
        "retry_count": next_retry,
        "best_question_json": best_q,
        "best_validation": best_val,
        "best_score": best_score,
    }


def refuse_node(state: AgentState) -> dict:
    """Nút Từ chối Sinh câu hỏi khi Agentic RAG phát hiện yêu cầu ngoài phạm vi Chủ đề F SGK (Insufficient-Evidence Refusal)."""
    ev = state.get("evidence_package") or {}
    trace = ev.get("agentic_trace") if isinstance(ev, dict) else {}
    reason = str(
        (trace or {}).get("refusal_reason")
        or "INSUFFICIENT_EVIDENCE: Chủ đề yêu cầu vượt ngoài phạm vi Chủ đề F SGK Tin học 10."
    )
    print(f"[NODE 1B - AGENTIC REFUSAL] Từ chối sinh câu hỏi để chống ảo giác: {reason}", flush=True)
    refusal_val = {
        "is_pass": False,
        "refused": True,
        "refusal_reason": reason,
        "diem_chat_luong": 0.0,
        "xep_loai": "TỪ CHỐI (NGOÀI PHẠM VI SGK)",
        "sandbox_verified": False,
        "tier1": {"passed": False, "errors": [reason]},
        "feedback": reason,
        "rubric_9_criteria": {"so_tieu_chi_dat": 0, "tong_tieu_chi": 9, "chi_tiet": {}},
    }
    return {
        "question_json": {},
        "best_question_json": {},
        "validation_result": refusal_val,
        "best_validation": refusal_val,
        "rubric_9_criteria": refusal_val["rubric_9_criteria"],
        "feedback": reason,
        "is_pass": False,
        "inference_provider": "agentic_insufficient_evidence_refusal",
    }


def _post_retrieve_router(state: AgentState) -> str:
    ev = state.get("evidence_package") or {}
    trace = ev.get("agentic_trace") if isinstance(ev, dict) else {}
    if isinstance(trace, dict) and bool(trace.get("refused", False)):
        return "refuse"
    return "generate"


def _router(state: AgentState) -> str:
    if state["is_pass"]:
        return "end"
    if state["retry_count"] >= MAX_RETRIES:
        print(f"   ⚠️ Đã đạt giới hạn {MAX_RETRIES} lần tự sửa lỗi. Trả về phiên bản tốt nhất.")
        return "end"
    return "generate"


workflow = StateGraph(AgentState)
workflow.add_node("retrieve", retrieve_node)
workflow.add_node("refuse", refuse_node)
workflow.add_node("generate", generate_node)
workflow.add_node("validate", validate_node)
workflow.set_entry_point("retrieve")
workflow.add_conditional_edges("retrieve", _post_retrieve_router, {"refuse": "refuse", "generate": "generate"})
workflow.add_edge("refuse", END)
workflow.add_edge("generate", "validate")
workflow.add_conditional_edges("validate", _router, {"generate": "generate", "end": END})
app = workflow.compile()


def generate_question(
    bai_hoc: str,
    loai_cau_hoi: str,
    chu_de_chi_tiet: str = "",
    muc_do: str = "TH",
    enable_logging: bool = True,
    avoid_snippets: list[str] | None = None,
    pre_retrieved_evidence: dict | None = None,
    used_blueprint_ids: set[str] | list[str] | None = None,
    recent_blueprint_ids: set[str] | list[str] | None = None,
    use_neuro_symbolic: bool = True,
    llm_config: dict | None = None,
) -> dict:
    """Hàm giao diện chuẩn chạy trọn vòng lặp Neuro-Symbolic Agentic RAG 2 tầng kiểm định + ghi log CSV."""
    t0 = time.time()
    norm_llm_cfg = normalize_llm_config(llm_config)
    safe_chu_de = (
        _redact_pii_for_cloud(chu_de_chi_tiet, is_public_prompt=False)
        if norm_llm_cfg["backend"] == "cloud"
        else chu_de_chi_tiet
    )
    initial_state: AgentState = {
        "bai_hoc": bai_hoc,
        "chu_de_chi_tiet": safe_chu_de,
        "loai_cau_hoi": loai_cau_hoi.strip().upper(),
        "muc_do": muc_do,
        "chi_bao_NLc": [],
        "use_neuro_symbolic": bool(use_neuro_symbolic),
        "avoid_snippets": list(avoid_snippets) if avoid_snippets else [],
        "used_blueprint_ids": list(used_blueprint_ids) if used_blueprint_ids else [],
        "recent_blueprint_ids": list(recent_blueprint_ids) if recent_blueprint_ids else [],
        "blueprint_id": "",
        "symbolic_skeleton": {},
        "evidence_package": dict(pre_retrieved_evidence) if isinstance(pre_retrieved_evidence, dict) else {},
        "prompt_tokens": 0,
        "question_json": {},
        "best_question_json": {},
        "best_validation": {},
        "best_score": -1.0,
        "validation_result": {},
        "rubric_9_criteria": {},
        "feedback": "",
        "is_pass": False,
        "retry_count": 0,
        "latency_sec": 0.0,
        "log_timestamp": "",
        "inference_provider": "cloud_openai_compatible" if norm_llm_cfg["backend"] == "cloud" else "local_ollama",
        "llm_config": norm_llm_cfg,
        "used_local_fallback": False,
        "llm_backend_used": get_llm_backend_label(norm_llm_cfg),
    }
    final_state = app.invoke(initial_state)
    latency_sec = round(time.time() - t0, 2)
    final_state["latency_sec"] = latency_sec

    if not final_state["is_pass"] and final_state.get("best_question_json"):
        final_state["question_json"] = final_state["best_question_json"]
        if final_state.get("best_validation"):
            final_state["validation_result"] = final_state["best_validation"]

    val = final_state.get("validation_result", {})
    if val.get("rubric_9_criteria"):
        final_state["rubric_9_criteria"] = val["rubric_9_criteria"]
    if not final_state.get("chi_bao_NLc"):
        nlc_codes, _ = _resolve_chi_bao_nlc(
            final_state.get("evidence_package"),
            final_state.get("bai_hoc", bai_hoc),
            final_state.get("loai_cau_hoi", loai_cau_hoi),
        )
        final_state["chi_bao_NLc"] = nlc_codes
    rule_pass = bool(val.get("tier1", {}).get("passed", False))
    sb_verified = bool(val.get("sandbox_verified", False))
    fuzzy_score = float(val.get("diem_chat_luong", 0.0))

    if enable_logging:
        logged = log_generation_event(
            bai_hoc=final_state["bai_hoc"],
            muc_do=final_state["muc_do"],
            loai_cau_hoi=final_state["loai_cau_hoi"],
            rule_pass=rule_pass,
            sandbox_verified=sb_verified,
            fuzzy_score=fuzzy_score,
            retry_count=final_state["retry_count"],
            latency_sec=latency_sec,
            trang_thai_duyet="CHO_DUYET",
            inference_provider=str(final_state.get("inference_provider") or "local_ollama"),
        )
        final_state["log_timestamp"] = logged["timestamp"]

    final_state["llm_config"] = {}
    return final_state


def _build_batch_dynamic_prompt(
    part_specs: list[dict],
    part_evidences: list[dict] | None = None,
) -> tuple[str, int]:
    """
    Dựng 1 prompt lô (Batch) duy nhất cho toàn bộ các câu của 1 Phần thi:
      - Đính kèm concept_id, bai_hoc, muc_do, escalation_operator, scenario_tag của từng slot.
      - Đính kèm trích yếu ngắn gọn từ ChromaDB v2 (khử trùng theo bài học để tối ưu token).
      - Bắt buộc mỗi câu trả kèm `code_mau` Python chạy được in ra đáp án; TRUE_FALSE kèm `verify_exprs`.
    """
    loai = str((part_specs[0] if part_specs else {}).get("loai_cau_hoi") or "MCQ").strip().upper()
    ev_list = part_evidences or []

    # Gom trích yếu SGK ngắn gọn theo từng bài học duy nhất trong lô
    sgk_by_lesson: dict[str, str] = {}
    for ev in ev_list:
        if not isinstance(ev, dict):
            continue
        bh = str(ev.get("bai_hoc") or "").strip()
        if bh and bh not in sgk_by_lesson:
            chunks = ev.get("sgk_chunks") or []
            if chunks:
                txt = re.sub(r"\s+", " ", str(chunks[0].get("content", "")).strip())[:160]
                if txt:
                    sgk_by_lesson[bh] = txt

    sgk_block = "\n".join(f"- [{bh}]: {txt}" for bh, txt in sgk_by_lesson.items()) or "- (Theo SGK Tin học 10 KNTT)"

    slot_lines: list[str] = []
    for i, sp in enumerate(part_specs, 1):
        slot_lines.append(
            f"{i}. slot_index={sp.get('slot_index', i)} | bai_hoc={sp.get('bai_hoc')} | "
            f"concept_id={sp.get('concept_id', '')} | muc_do={sp.get('muc_do', 'TH')} | "
            f"yeu_cau={sp.get('level_requirement') or sp.get('ten_khai_niem') or ''} | "
            f"operator={sp.get('operator_id', '')} ({sp.get('operator_huong_dan', '')}) | "
            f"boi_canh={sp.get('scenario_tag', '')}"
        )

    if loai == "MCQ":
        item_schema = (
            '{"slot_index": 1, "cau_hoi": "Câu hỏi Python mới hoàn toàn kèm đoạn mã nếu cần", '
            '"code_mau": "Đoạn mã Python 3 thuần chạy được in ra đáp án bằng print()", '
            '"A": "...", "B": "...", "C": "...", "D": "...", "dap_an": "A", '
            '"giai_thich": "Giải thích từng bước", "trich_dan_sgk": "1 câu nguyên văn từ SGK"}'
        )
    elif loai == "SHORT_ANSWER":
        item_schema = (
            '{"slot_index": 1, "cau_hoi": "Câu hỏi truy vết code Python mới hoàn toàn", '
            '"code_mau": "Mã Python 3 thuần chạy được có print() in đúng đáp án", '
            '"dap_an_ngan": "1 giá trị ngắn duy nhất", '
            '"giai_thich": "Giải thích từng bước", "trich_dan_sgk": "1 câu nguyên văn từ SGK"}'
        )
    elif loai == "TRUE_FALSE":
        item_schema = (
            '{"slot_index": 1, "cau_hoi_chung": "Tình huống thực tế + đoạn code Python mới hoàn toàn\\nXét các phát biểu sau:", '
            '"code_mau": "Mã Python 3 thuần định nghĩa đúng biến/hàm của đề (chạy không lỗi)", '
            '"verify_exprs": ["biểu_thức_bool_a", "biểu_thức_bool_b", "biểu_thức_bool_c", "biểu_thức_bool_d"], '
            '"a": {"menh_de": "Mức NB", "dap_an": "Đúng", "giai_thich": "..."}, '
            '"b": {"menh_de": "Mức TH", "dap_an": "Sai", "giai_thich": "..."}, '
            '"c": {"menh_de": "Mức TH/VD", "dap_an": "Đúng", "giai_thich": "..."}, '
            '"d": {"menh_de": "Mức VD", "dap_an": "Sai", "giai_thich": "..."}, '
            '"trich_dan_sgk": "1 câu nguyên văn từ SGK"}'
        )
    else:  # ESSAY_CODE
        item_schema = (
            '{"slot_index": 1, "tinh_huong": "Bài toán thực tế mới kèm dữ liệu cụ thể (không lộ code)", '
            '"yeu_cau_hoc_sinh": "Yêu cầu viết chương trình Python lớp 10", '
            '"code_mau": "Mã Python 3 thuần giải bài toán mẫu (in kết quả bằng print(), không dùng input())", '
            '"dap_an_mau": "Giống code_mau", '
            '"tieu_chi_cham_diem": ["Tiêu chí 1 (0.3đ)", "Tiêu chí 2 (0.4đ)", "Tiêu chí 3 (0.3đ)"], '
            '"trich_dan_sgk": "1 câu nguyên văn từ SGK"}'
        )

    prompt = (
        f"VAI TRÒ: Chuyên gia ra đề Tin học 10 (SGK Kết nối tri thức – Chủ đề F, dạng {loai}).\n"
        f"### TRÍCH YẾU SGK:\n{sgk_block}\n\n"
        f"### DANH SÁCH {len(part_specs)} CÂU CẦN SÁNG TÁC MỚI (TUYỆT ĐỐI KHÔNG CHỈ ĐỔI SỐ, MỖI CÂU 1 BỐI CẢNH & CẤU TRÚC CODE KHÁC NHAU):\n"
        + "\n".join(slot_lines)
        + "\n\n### QUY TẮC BẮT BUỘC:\n"
        "- Mức NB: cú pháp/nhận diện 1 bước. Mức TH: thêm điều kiện/truy vết 2–3 bước. Mức VD: ghép tầng cấu trúc (for/while + if, hàm, bẫy biên/off-by-one), AST phức tạp hơn hẳn.\n"
        "- KHÔNG dùng thư viện ngoài (chỉ Python thuần hoặc math/random), KHÔNG dùng open()/eval()/exec()/class/lambda.\n"
        "- Bắt buộc trả kèm `code_mau` Python chạy được trực tiếp (không cần input()) để hệ thống Sandbox kiểm chứng ngược đáp án.\n"
        "- Trích dẫn `trich_dan_sgk` sạch, KHÔNG kèm chỉ thị prompt.\n"
        f"- CHỈ xuất DUY NHẤT 1 JSON dạng:\n{{\"items\": [{item_schema}, ...]}}"
    )
    return prompt, estimate_tokens(prompt)


def _generate_batch_dynamic(
    part_specs: list[dict],
    llm_config: dict | None,
    *,
    part_evidences: list[dict] | None = None,
    min_interval_sec: float = 4.0,
) -> dict:
    """
    Sinh toàn bộ câu hỏi của 1 Phần bằng ĐÚNG 1 request Cloud/LLM duy nhất (Batching) + Reverse Sandbox.
    Khi gặp HTTP 429: đọc header `Retry-After`, đợi & retry tối đa 2 lần cho giới hạn phút;
    nếu vẫn lỗi hoặc hết quota ngày -> ném `CloudQuotaExhaustedError` (ẩn tuyệt đối api_key).
    """
    if not part_specs:
        return {
            "items": [],
            "failed_slots": [],
            "cloud_requests": 0,
            "sandbox_first_pass": 0,
            "auto_synced_count": 0,
            "llm_backend_used": get_llm_backend_label(llm_config),
        }

    cfg = normalize_llm_config(llm_config)
    api_key = cfg.get("api_key", "")
    ev_list = part_evidences if isinstance(part_evidences, list) else [{} for _ in part_specs]
    safe_part_specs = (
        [
            {
                **sp,
                "chu_de_chi_tiet": _redact_pii_for_cloud(
                    str(sp.get("chu_de_chi_tiet") or ""), is_public_prompt=False
                ),
            }
            for sp in part_specs
        ]
        if cfg["backend"] == "cloud"
        else part_specs
    )
    prompt_text, prompt_tokens = _build_batch_dynamic_prompt(safe_part_specs, ev_list)
    cloud_requests = 0

    if cfg["backend"] == "cloud":
        cloud_requests += 1
        raw_text, _fr = _call_cloud_openai_compatible_with_meta(
            system_prompt=DEFAULT_SYSTEM_PROMPT,
            user_prompt=prompt_text,
            llm_config=cfg,
            temperature=0.35,
            max_tokens=None,
            timeout_sec=CLOUD_API_TIMEOUT_SEC,
            min_interval_sec=min_interval_sec,
        )
    else:
        raw_text = call_ollama_json(
            prompt_text,
            temperature=0.35,
            num_predict=max(620, 260 * len(part_specs)),
            num_ctx=DEFAULT_OLLAMA_NUM_CTX,
        )

    parsed = _extract_json_object(raw_text)
    raw_items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(raw_items, list):
        raw_items = []

    by_slot_idx: dict[int, dict] = {}
    for pos, it in enumerate(raw_items):
        if not isinstance(it, dict):
            continue
        sidx = it.get("slot_index")
        if isinstance(sidx, int):
            by_slot_idx[sidx] = it
        elif pos < len(part_specs):
            by_slot_idx[int(part_specs[pos].get("slot_index", pos + 1))] = it

    verified_items: list[dict] = []
    failed_slots: list[dict] = []
    sb_first_pass = 0
    auto_synced_cnt = 0

    for idx, (sp, ev) in enumerate(zip(part_specs, ev_list), 1):
        slot_id = int(sp.get("slot_index", idx))
        cand_q = by_slot_idx.get(slot_id) or (raw_items[idx - 1] if idx - 1 < len(raw_items) and isinstance(raw_items[idx - 1], dict) else None)
        loai = str(sp.get("loai_cau_hoi") or "MCQ").strip().upper()
        muc_do = str(sp.get("muc_do") or "TH").strip().upper()
        bh = str(sp.get("bai_hoc") or (ev.get("bai_hoc") if isinstance(ev, dict) else "Bài 19"))
        raw_nlc = list(sp.get("chi_bao_NLc") or [])
        nlc_codes = [
            str(x.get("ma", "")).strip() if isinstance(x, dict) else str(x).strip()
            for x in raw_nlc
            if (isinstance(x, dict) and str(x.get("ma", "")).strip()) or (not isinstance(x, dict) and str(x).strip())
        ]
        if not nlc_codes:
            nlc_codes, _ = _resolve_chi_bao_nlc(ev if isinstance(ev, dict) else None, bh, loai)

        if not isinstance(cand_q, dict) or not cand_q:
            failed_slots.append({"spec": sp, "evidence": ev, "reason": "Thiếu câu hỏi trong phản hồi lô JSON"})
            continue

        q_clean = dict(cand_q)
        q_clean.pop("slot_index", None)
        rv = reverse_verify_dynamic_question(q_clean, loai_cau_hoi=loai, evidence_package=ev, muc_do=muc_do)
        val_res = rv.get("validation_result") or {}
        if rv.get("sandbox_verified"):
            sb_first_pass += 1
        if rv.get("auto_synced"):
            auto_synced_cnt += 1

        if rv.get("ok") and not rv.get("needs_replacement") and bool(val_res.get("is_pass", True)):
            verified_items.append({
                "bai_hoc": bh,
                "loai_cau_hoi": loai,
                "muc_do": muc_do,
                "chi_bao_NLc": nlc_codes,
                "chu_de_chi_tiet": str(sp.get("chu_de_chi_tiet") or ""),
                "phan_bo_y_abcd": sp.get("phan_bo_y_abcd"),
                "phan_nhanh": sp.get("phan_nhanh"),
                "yeu_cau_can_dat": sp.get("yeu_cau_can_dat"),
                "blueprint_id": f"DYN_{sp.get('concept_id', 'CONCEPT')}_{muc_do}_{sp.get('operator_id', 'OP')}",
                "concept_id": sp.get("concept_id", ""),
                "operator_id": sp.get("operator_id", ""),
                "scenario_tag": sp.get("scenario_tag", ""),
                "question_json": rv["question_json"],
                "validation_result": val_res,
                "rubric_9_criteria": val_res.get("rubric_9_criteria", {}),
                "retry_count": 0,
                "prompt_tokens": prompt_tokens // max(1, len(part_specs)),
                "latency_sec": 0.0,
                "log_timestamp": "",
                "reverse_sandbox_verified": bool(rv.get("sandbox_verified")),
                "auto_synced": bool(rv.get("auto_synced")),
                "sync_notes": list(rv.get("sync_notes") or []),
                "llm_backend_used": get_llm_backend_label(cfg),
            })
        else:
            failed_slots.append({
                "spec": sp,
                "evidence": ev,
                "reason": rv.get("error") or val_res.get("feedback") or "Không đạt kiểm chứng ngược Sandbox",
            })

    return {
        "items": verified_items,
        "failed_slots": failed_slots,
        "cloud_requests": cloud_requests,
        "sandbox_first_pass": sb_first_pass,
        "auto_synced_count": auto_synced_cnt,
        "llm_backend_used": get_llm_backend_label(cfg),
    }


def generate_seed_mutated_question(
    slot: dict,
    llm_config: dict | None = None,
    *,
    pre_retrieved_evidence: dict | None = None,
    used_blueprint_ids: set[str] | list[str] | None = None,
    recent_blueprint_ids: set[str] | list[str] | None = None,
    enable_logging: bool = True,
) -> dict:
    """
    Chế độ Lai hạt giống (Blueprint + Biến dị nâng bậc) tối ưu cho Local Ollama 3B:
      - Lấy 1 Blueprint gốc làm hạt giống an toàn.
      - Yêu cầu LLM nâng bậc/thêm tình huống theo `operator_id` + `scenario_tag` và trả kèm `code_mau`.
      - Kiểm chứng ngược bằng Python Sandbox; nếu biến dị làm gãy code/rớt Rubric -> khôi phục hạt giống gốc.
    """
    t0 = time.time()
    cfg = normalize_llm_config(llm_config)
    bh = str(slot.get("bai_hoc") or "Bài 19")
    loai = str(slot.get("loai_cau_hoi") or "MCQ").strip().upper()
    muc_do = str(slot.get("muc_do") or "TH").strip().upper()
    raw_slot_detail = str(slot.get("chu_de_chi_tiet") or "")
    safe_slot_detail = (
        _redact_pii_for_cloud(raw_slot_detail, is_public_prompt=False)
        if cfg["backend"] == "cloud"
        else raw_slot_detail
    )
    ev = pre_retrieved_evidence if isinstance(pre_retrieved_evidence, dict) and pre_retrieved_evidence.get("sgk_chunks") else retrieve_evidence_package(
        bai_hoc=bh,
        loai_cau_hoi=loai,
        chu_de_chi_tiet=safe_slot_detail,
        muc_do=muc_do,
        max_context_tokens=500,
    )
    skeleton = build_verified_skeleton(
        bai_hoc=bh,
        loai_cau_hoi=loai,
        muc_do=muc_do,
        used_blueprint_ids=set(used_blueprint_ids or []),
        recent_blueprint_ids=set(recent_blueprint_ids or []),
        chu_de_chi_tiet=safe_slot_detail,
    )
    base_q = copy.deepcopy(skeleton.get("question_json") or {})
    op_hint = str(slot.get("operator_huong_dan") or "Thêm điều kiện hoặc tình huống thực tế phù hợp.")
    scn_tag = str(slot.get("scenario_tag") or "tinh_huong_hoc_duong")
    prompt = (
        f"VAI TRÒ: Biên tập viên Tin học 10 ({bh} - {loai} - bậc {muc_do}).\n"
        f"### HẠT GIỐNG GỐC:\n{json.dumps(base_q, ensure_ascii=False)[:750]}\n\n"
        f"### YÊU CẦU BIẾN DỊ (KHÔNG CHỈ ĐỔI SỐ):\n"
        f"- Toán tử biến dị: {op_hint}\n"
        f"- Bối cảnh gợi ý: {scn_tag}\n"
        f"- Giữ đúng định dạng JSON gốc và BẮT BUỘC thêm trường `code_mau` là mã Python 3 thuần chạy được (in đáp án bằng print()).\n"
        f"- CHỈ xuất DUY NHẤT 1 JSON hợp lệ."
    )
    prompt_tokens = estimate_tokens(prompt)
    used_fb = False
    backend_label = get_llm_backend_label(cfg)
    mutated_ok = False
    final_q = base_q
    final_val: dict = {}
    sb_verified = False
    auto_synced = False
    sync_notes: list[str] = []

    try:
        raw_text, _prov, fb_now, backend_label = _invoke_llm_routed(
            prompt,
            cfg,
            temperature=0.25,
            num_predict=NEURAL_POLISH_NUM_PREDICT.get(loai, 220) + 140,
            system_prompt=DEFAULT_SYSTEM_PROMPT,
        )
        used_fb = fb_now
        cand = _extract_json_object(raw_text)
        if cand:
            rv = reverse_verify_dynamic_question(cand, loai_cau_hoi=loai, evidence_package=ev, muc_do=muc_do)
            v_cand = rv.get("validation_result") or {}
            if rv.get("ok") and not rv.get("needs_replacement") and bool(v_cand.get("is_pass", False)):
                final_q = rv["question_json"]
                final_val = v_cand
                sb_verified = bool(rv.get("sandbox_verified"))
                auto_synced = bool(rv.get("auto_synced"))
                sync_notes = list(rv.get("sync_notes") or [])
                mutated_ok = True
    except SSRFBlockedError:
        raise
    except RuntimeError:
        if cfg["backend"] == "cloud" and not cfg.get("fallback_local", False):
            raise
        if cfg["backend"] == "cloud":
            used_fb = True
            backend_label = f"{get_llm_backend_label(cfg)} (Fallback Local Symbolic)"
    except Exception:
        if cfg["backend"] == "cloud" and cfg.get("fallback_local", False):
            used_fb = True
            backend_label = f"{get_llm_backend_label(cfg)} (Fallback Local Symbolic)"

    if not mutated_ok:
        final_q = _merge_symbolic_and_neural(skeleton, {}, loai, ev)
        final_val = validate_question(final_q, loai, ev, muc_do=muc_do)
        sb_verified = bool(final_val.get("sandbox_verified", False))

    final_lesson = skeleton.get("bai_hoc", bh)
    nlc_codes, _ = _resolve_chi_bao_nlc(ev if final_lesson == bh else None, final_lesson, loai)
    latency_sec = round(time.time() - t0, 2)
    log_ts = ""
    if enable_logging:
        logged = log_generation_event(
            bai_hoc=final_lesson,
            muc_do=muc_do,
            loai_cau_hoi=loai,
            rule_pass=bool(final_val.get("tier1", {}).get("passed", False)),
            sandbox_verified=sb_verified,
            fuzzy_score=float(final_val.get("diem_chat_luong", 0.0)),
            retry_count=0,
            latency_sec=latency_sec,
            trang_thai_duyet="CHO_DUYET",
            inference_provider="seed_mutation" if mutated_ok else "seed_blueprint_safe",
        )
        log_ts = logged["timestamp"]

    return {
        "bai_hoc": final_lesson,
        "loai_cau_hoi": loai,
        "muc_do": muc_do,
        "chi_bao_NLc": nlc_codes,
        "blueprint_id": (
            f"MUT_{skeleton.get('blueprint_id', '')}_{muc_do}" if mutated_ok else skeleton.get("blueprint_id", "")
        ),
        "concept_id": slot.get("concept_id", ""),
        "operator_id": slot.get("operator_id", ""),
        "scenario_tag": slot.get("scenario_tag", ""),
        "question_json": final_q,
        "validation_result": final_val,
        "rubric_9_criteria": final_val.get("rubric_9_criteria", {}),
        "retry_count": 0,
        "prompt_tokens": prompt_tokens,
        "latency_sec": latency_sec,
        "log_timestamp": log_ts,
        "is_pass": bool(final_val.get("is_pass", False)),
        "reverse_sandbox_verified": sb_verified,
        "auto_synced": auto_synced,
        "sync_notes": sync_notes,
        "used_local_fallback": used_fb,
        "llm_backend_used": backend_label,
        "llm_config": {},
    }


if __name__ == "__main__":
    print("=== KIỂM THỬ GENERATOR BƯỚC 3 (1-SHOT + CHỐNG GIỮ CHỖ + SANDBOX) ===")

    print("\n================ TEST 1: MCQ - BÀI 19 ================")
    r1 = generate_question("Bài 19: Câu lệnh rẽ nhánh if", "MCQ", muc_do="TH")
    v1 = r1["validation_result"]
    print(f"Xếp loại: {v1.get('xep_loai')} | Điểm: {v1.get('diem_chat_luong')} | Sandbox: {v1.get('sandbox_verified')} | Tokens: {r1['prompt_tokens']} | Retries: {r1['retry_count']} | Latency: {r1['latency_sec']}s")
    print(json.dumps(r1["question_json"], ensure_ascii=False, indent=2))

    print("\n================ TEST 2: TRUE_FALSE - BÀI 20 ================")
    r2 = generate_question("Bài 20: Câu lệnh lặp for", "TRUE_FALSE", muc_do="TH")
    v2 = r2["validation_result"]
    print(f"Xếp loại: {v2.get('xep_loai')} | Điểm: {v2.get('diem_chat_luong')} | Sandbox: {v2.get('sandbox_verified')} | Tokens: {r2['prompt_tokens']} | Retries: {r2['retry_count']} | Latency: {r2['latency_sec']}s")
    print(json.dumps(r2["question_json"], ensure_ascii=False, indent=2))
