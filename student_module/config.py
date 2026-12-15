# -*- coding: utf-8 -*-
"""
Cấu hình Dual-Profile & bộ nạp .env không phụ thuộc thư viện ngoài
cho student_module (Local Ollama 4GB VRAM / OpenAI-compatible Redacted API /
Deterministic Offline).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Optional

VALID_DEPLOYMENT_ENVS: tuple[str, ...] = (
    "dev",
    "internet_cloud",
    "classroom_pilot",
)

VALID_INFERENCE_MODES: tuple[str, ...] = (
    "local_ollama",
    "openai_compatible_redacted",
    "deterministic_offline",
)

VALID_LESSONS: tuple[str, ...] = tuple(f"Bài {i}" for i in range(16, 33))
VALID_QUESTION_TYPES: tuple[str, ...] = (
    "MCQ",
    "TRUE_FALSE",
    "SHORT_ANSWER",
    "ESSAY_CODE",
)
VALID_DIFFICULTIES: tuple[str, ...] = ("NB", "TH", "VD")
VALID_NLC_CODES: tuple[str, ...] = ("CC1", "CC2", "CC4", "CS1", "CS2", "CS3")

_INFERENCE_MODE_ALIASES: dict[str, str] = {
    "api_dev_only": "openai_compatible_redacted",
    "redacted_api_dev": "openai_compatible_redacted",
    "redacted_api_eval": "openai_compatible_redacted",
    "ollama": "local_ollama",
    "local": "local_ollama",
    "offline": "deterministic_offline",
    "deterministic": "deterministic_offline",
}


def default_repo_root() -> Path:
    """Trả về đường dẫn thư mục gốc kho mã nguồn NCKH_A.I_Sinhde_Auto."""
    return Path(__file__).resolve().parent.parent


def load_dotenv_file(env_path: Path | str) -> dict[str, str]:
    """
    Đọc tệp .env bằng thuần thư viện chuẩn Python (0 phụ thuộc PyPI).
    Hỗ trợ dòng chú thích '#', tiền tố 'export ', giá trị có nháy đơn/nháy kép.
    """
    path = Path(env_path)
    if not path.is_file():
        return {}

    parsed: dict[str, str] = {}
    with path.open("r", encoding="utf-8-sig") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, raw_val = line.split("=", 1)
            key = key.strip()
            if not key:
                continue
            val = raw_val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                quote_char = val[0]
                val = val[1:-1]
                if quote_char == '"':
                    val = (
                        val.replace("\\n", "\n")
                        .replace("\\r", "\r")
                        .replace("\\t", "\t")
                        .replace('\\"', '"')
                    )
            else:
                # Xóa chú thích cuối dòng nếu có dấu cách trước '#'
                if " #" in val:
                    val = val.split(" #", 1)[0].strip()
            parsed[key] = val
    return parsed


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def _parse_int(raw: Any, default: int) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _parse_float(raw: Any, default: float) -> float:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        return default


def _normalize_inference_mode(raw: str) -> str:
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return "local_ollama"
    cleaned = _INFERENCE_MODE_ALIASES.get(cleaned, cleaned)
    if cleaned not in VALID_INFERENCE_MODES:
        raise ValueError(
            f"Chế độ suy luận '{raw}' không hợp lệ. "
            f"Chỉ hỗ trợ: {', '.join(VALID_INFERENCE_MODES)}."
        )
    return cleaned


def _normalize_deployment_env(raw: str) -> str:
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return "dev"
    if cleaned not in VALID_DEPLOYMENT_ENVS:
        raise ValueError(
            f"Môi trường triển khai '{raw}' không hợp lệ. "
            f"Chỉ hỗ trợ: {', '.join(VALID_DEPLOYMENT_ENVS)}."
        )
    return cleaned


@dataclass(frozen=True)
class StudentModuleConfig:
    """
    Cấu hình thống nhất cho toàn bộ student_module theo kiến trúc Dual-Profile:
    - Hồ sơ Local: inference_mode='local_ollama' (LLaMA 3.2 3B, 4GB VRAM).
    - Hồ sơ Cloud/CPU-only: inference_mode='openai_compatible_redacted' (qua PayloadRedactor).
    - Hồ sơ Offline 0-VRAM: inference_mode='deterministic_offline'.
    """

    repo_root: Path = default_repo_root()
    deployment_env: str = "dev"
    inference_mode: str = "local_ollama"
    allow_external_api_fallback: bool = False

    # Cấu hình Local Ollama (RTX 3050 4GB VRAM)
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "llama3.2_tinhoc10"
    ollama_num_ctx: int = 2048
    tier1_num_predict: int = 120
    tier2_num_predict: int = 180
    ollama_temperature: float = 0.20
    ollama_keep_alive: str = "5m"
    ollama_request_timeout_sec: float = 20.0
    vram_acquire_timeout_sec: float = 25.0

    # Cấu hình OpenAI-compatible REST (Groq / OpenRouter / Gemini)
    api_base_url: str = ""
    api_key: str = ""
    api_model: str = ""
    api_timeout_sec: float = 20.0
    api_temperature: float = 0.35

    # Bảo vệ triển khai Internet Cloud, phân quyền GV/HS & giới hạn tài nguyên
    classroom_passcode: Optional[str] = None
    teacher_pin: Optional[str] = None
    teacher_pin_hash: Optional[str] = None
    rate_limit_per_min: int = 15
    max_concurrent_sandboxes: int = 4

    # Lưu trữ bền vững (hỗ trợ volume ngoài qua STUDENT_DATA_DIR chống mất dữ liệu ephemeral)
    student_data_dir: Optional[Path] = None
    student_db_backend: str = "sqlite"

    # Đường dẫn dữ liệu neo vào repo_root / student_data_dir (tự động điền nếu để None)
    exam_vault_path: Optional[Path] = None
    legacy_question_bank_path: Optional[Path] = None
    practice_vault_path: Optional[Path] = None
    practice_recent_path: Optional[Path] = None
    seed_pack_path: Optional[Path] = None
    telemetry_db_path: Optional[Path] = None
    redaction_audit_path: Optional[Path] = None
    vram_lock_path: Optional[Path] = None
    ma_tran_path: Optional[Path] = None
    glossary_path: Optional[Path] = None
    chroma_sqlite_path: Optional[Path] = None

    def __post_init__(self) -> None:
        root = Path(self.repo_root).resolve()
        object.__setattr__(self, "repo_root", root)
        object.__setattr__(
            self, "deployment_env", _normalize_deployment_env(self.deployment_env)
        )
        object.__setattr__(
            self, "inference_mode", _normalize_inference_mode(self.inference_mode)
        )
        object.__setattr__(
            self,
            "allow_external_api_fallback",
            bool(self.allow_external_api_fallback),
        )
        object.__setattr__(self, "ollama_host", str(self.ollama_host).rstrip("/"))
        object.__setattr__(
            self,
            "classroom_passcode",
            str(self.classroom_passcode).strip()
            if self.classroom_passcode and str(self.classroom_passcode).strip()
            else None,
        )
        object.__setattr__(
            self,
            "teacher_pin",
            str(self.teacher_pin).strip()
            if self.teacher_pin and str(self.teacher_pin).strip()
            else None,
        )
        object.__setattr__(
            self,
            "teacher_pin_hash",
            str(self.teacher_pin_hash).strip().lower()
            if self.teacher_pin_hash and str(self.teacher_pin_hash).strip()
            else None,
        )
        object.__setattr__(self, "ollama_num_ctx", max(512, int(self.ollama_num_ctx)))
        object.__setattr__(
            self, "tier1_num_predict", max(32, int(self.tier1_num_predict))
        )
        object.__setattr__(
            self, "tier2_num_predict", max(32, int(self.tier2_num_predict))
        )
        object.__setattr__(
            self,
            "ollama_request_timeout_sec",
            max(1.0, float(self.ollama_request_timeout_sec)),
        )
        object.__setattr__(
            self,
            "vram_acquire_timeout_sec",
            max(0.1, float(self.vram_acquire_timeout_sec)),
        )
        object.__setattr__(
            self,
            "api_timeout_sec",
            max(1.0, float(self.api_timeout_sec)),
        )
        object.__setattr__(
            self,
            "api_temperature",
            max(0.0, min(2.0, float(self.api_temperature))),
        )
        object.__setattr__(
            self, "rate_limit_per_min", max(1, int(self.rate_limit_per_min))
        )
        object.__setattr__(
            self,
            "max_concurrent_sandboxes",
            max(1, int(self.max_concurrent_sandboxes)),
        )
        object.__setattr__(
            self,
            "student_db_backend",
            str(self.student_db_backend or "sqlite").strip().lower() or "sqlite",
        )

        repo_data_dir = root / "data"
        if self.student_data_dir is not None:
            mutable_dir = Path(self.student_data_dir)
            if not mutable_dir.is_absolute():
                mutable_dir = (root / mutable_dir).resolve()
            else:
                mutable_dir = mutable_dir.resolve()
            object.__setattr__(self, "student_data_dir", mutable_dir)
        else:
            mutable_dir = repo_data_dir

        defaults: dict[str, Path] = {
            "exam_vault_path": mutable_dir / "exam_vault.json",
            "legacy_question_bank_path": repo_data_dir / "question_bank.json",
            "practice_vault_path": mutable_dir / "practice_vault.json",
            "practice_recent_path": mutable_dir / "practice_recent_blueprints.json",
            "seed_pack_path": root / "student_module" / "data" / "seed_practice_pack.json",
            "telemetry_db_path": mutable_dir / "student_telemetry.db",
            "redaction_audit_path": mutable_dir / "redaction_audit.jsonl",
            "vram_lock_path": mutable_dir / ".gpu_vram.lock",
            "ma_tran_path": repo_data_dir / "ma_tran_de.json",
            "glossary_path": repo_data_dir / "grounded_glossary.json",
            "chroma_sqlite_path": repo_data_dir / "chroma_db_v2" / "chroma.sqlite3",
        }
        for attr_name, default_path in defaults.items():
            current = getattr(self, attr_name)
            resolved = default_path if current is None else Path(current)
            if not resolved.is_absolute():
                resolved = (root / resolved).resolve()
            object.__setattr__(self, attr_name, resolved)

    @property
    def is_classroom_pilot(self) -> bool:
        """Trả về True khi hệ thống đang khóa cứng chế độ thí điểm lớp học thật."""
        return self.deployment_env == "classroom_pilot"

    @property
    def is_external_api_permitted(self) -> bool:
        """
        API ngoài chỉ được phép khi KHÔNG ở chế độ classroom_pilot VÀ đã bật
        tường minh allow_external_api_fallback kèm api_base_url + api_model hợp lệ
        (đồng bộ 100% với PrivacyRedactedAPIAdapter._assert_security_gates).
        """
        if self.is_classroom_pilot:
            return False
        if not self.allow_external_api_fallback:
            return False
        return bool(str(self.api_base_url).strip()) and bool(
            str(self.api_model).strip()
        )

    def with_overrides(self, **kwargs: Any) -> "StudentModuleConfig":
        """Tạo bản sao cấu hình với các trường ghi đè phục vụ kiểm thử/nhúng."""
        return replace(self, **kwargs)

    @classmethod
    def from_env(
        cls,
        repo_root: Optional[Path | str] = None,
        env_path: Optional[Path | str] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> "StudentModuleConfig":
        """
        Khởi tạo cấu hình từ biến môi trường và tệp .env (ưu tiên os.environ > .env > mặc định).
        """
        root = Path(repo_root).resolve() if repo_root is not None else default_repo_root()
        dotenv_candidates = [
            Path(env_path) if env_path is not None else root / ".env",
        ]
        if env_path is None:
            dotenv_candidates.append(root / "student_module" / ".env")

        file_env: dict[str, str] = {}
        for candidate in dotenv_candidates:
            if candidate.is_file():
                file_env.update(load_dotenv_file(candidate))

        active_env: Mapping[str, str] = os.environ if environ is None else environ

        def _get(*keys: str, default: str = "") -> str:
            for key in keys:
                if key in active_env and str(active_env[key]).strip() != "":
                    return str(active_env[key]).strip()
            for key in keys:
                if key in file_env and str(file_env[key]).strip() != "":
                    return str(file_env[key]).strip()
            return default

        deployment_env = _get("DEPLOYMENT_ENV", "STUDENT_DEPLOYMENT_ENV", default="dev")
        inference_mode = _get(
            "STUDENT_INFERENCE_MODE", "INFERENCE_MODE", default="local_ollama"
        )
        allow_fallback = _parse_bool(
            _get("ALLOW_EXTERNAL_API_FALLBACK", default="false"), default=False
        )

        ollama_host = _get("OLLAMA_HOST", default="http://localhost:11434")
        ollama_model = _get("OLLAMA_MODEL", default="llama3.2_tinhoc10")
        ollama_num_ctx = _parse_int(_get("OLLAMA_NUM_CTX", default="2048"), 2048)
        tier1_num_predict = _parse_int(_get("TIER1_NUM_PREDICT", default="120"), 120)
        tier2_num_predict = _parse_int(_get("TIER2_NUM_PREDICT", default="180"), 180)
        ollama_temperature = _parse_float(
            _get("OLLAMA_TEMPERATURE", default="0.20"), 0.20
        )
        ollama_keep_alive = _get("OLLAMA_KEEP_ALIVE", default="5m")
        ollama_req_timeout = _parse_float(
            _get("OLLAMA_REQUEST_TIMEOUT_SEC", default="20.0"), 20.0
        )
        vram_timeout = _parse_float(
            _get("VRAM_ACQUIRE_TIMEOUT_SEC", default="25.0"), 25.0
        )

        api_base_url = _get(
            "INFERENCE_BASE_URL", "STUDENT_API_BASE_URL", "API_BASE_URL", default=""
        )
        api_key = _get("INFERENCE_API_KEY", "STUDENT_API_KEY", "API_KEY", default="")
        api_model = _get(
            "INFERENCE_MODEL", "STUDENT_API_MODEL", "API_MODEL", default=""
        )
        api_timeout = _parse_float(
            _get(
                "INFERENCE_API_TIMEOUT_SEC",
                "STUDENT_API_TIMEOUT_SEC",
                "API_TIMEOUT_SEC",
                default="20.0",
            ),
            20.0,
        )
        api_temperature = _parse_float(
            _get(
                "INFERENCE_API_TEMPERATURE",
                "STUDENT_API_TEMPERATURE",
                "API_TEMPERATURE",
                default="0.35",
            ),
            0.35,
        )

        passcode = _get("CLASSROOM_PASSCODE", default="") or None
        teacher_pin = _get("STUDENT_TEACHER_PIN", "TEACHER_PIN", default="") or None
        teacher_pin_hash = (
            _get("STUDENT_TEACHER_PIN_HASH", "TEACHER_PIN_HASH", default="") or None
        )
        rate_limit = _parse_int(_get("RATE_LIMIT_PER_MIN", default="15"), 15)
        default_sandboxes = min(4, max(2, os.cpu_count() or 2))
        max_sandboxes = _parse_int(
            _get("MAX_CONCURRENT_SANDBOXES", default=str(default_sandboxes)),
            default_sandboxes,
        )
        db_backend = _get("STUDENT_DB_BACKEND", default="sqlite") or "sqlite"

        def _opt_path(*keys: str) -> Optional[Path]:
            raw = _get(*keys, default="")
            return Path(raw) if raw else None

        return cls(
            repo_root=root,
            deployment_env=deployment_env,
            inference_mode=inference_mode,
            allow_external_api_fallback=allow_fallback,
            ollama_host=ollama_host,
            ollama_model=ollama_model,
            ollama_num_ctx=ollama_num_ctx,
            tier1_num_predict=tier1_num_predict,
            tier2_num_predict=tier2_num_predict,
            ollama_temperature=ollama_temperature,
            ollama_keep_alive=ollama_keep_alive,
            ollama_request_timeout_sec=ollama_req_timeout,
            vram_acquire_timeout_sec=vram_timeout,
            api_base_url=api_base_url,
            api_key=api_key,
            api_model=api_model,
            api_timeout_sec=api_timeout,
            api_temperature=api_temperature,
            classroom_passcode=passcode,
            teacher_pin=teacher_pin,
            teacher_pin_hash=teacher_pin_hash,
            rate_limit_per_min=rate_limit,
            max_concurrent_sandboxes=max_sandboxes,
            student_data_dir=_opt_path("STUDENT_DATA_DIR"),
            student_db_backend=db_backend,
            exam_vault_path=_opt_path("STUDENT_EXAM_VAULT_PATH"),
            legacy_question_bank_path=_opt_path("STUDENT_LEGACY_BANK_PATH"),
            practice_vault_path=_opt_path("STUDENT_PRACTICE_VAULT_PATH"),
            practice_recent_path=_opt_path("STUDENT_PRACTICE_RECENT_PATH"),
            seed_pack_path=_opt_path("STUDENT_SEED_PACK_PATH"),
            telemetry_db_path=_opt_path("STUDENT_TELEMETRY_DB_PATH"),
            redaction_audit_path=_opt_path("STUDENT_REDACTION_AUDIT_PATH"),
            vram_lock_path=_opt_path("STUDENT_VRAM_LOCK_PATH"),
            ma_tran_path=_opt_path("STUDENT_MA_TRAN_PATH"),
            glossary_path=_opt_path("STUDENT_GLOSSARY_PATH"),
            chroma_sqlite_path=_opt_path("STUDENT_CHROMA_SQLITE_PATH"),
        )


def load_config(
    repo_root: Optional[Path | str] = None,
    env_path: Optional[Path | str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> StudentModuleConfig:
    """Hàm tiện ích nạp StudentModuleConfig từ môi trường và .env."""
    return StudentModuleConfig.from_env(
        repo_root=repo_root, env_path=env_path, environ=environ
    )


__all__ = [
    "VALID_DEPLOYMENT_ENVS",
    "VALID_INFERENCE_MODES",
    "VALID_LESSONS",
    "VALID_QUESTION_TYPES",
    "VALID_DIFFICULTIES",
    "VALID_NLC_CODES",
    "StudentModuleConfig",
    "default_repo_root",
    "load_dotenv_file",
    "load_config",
]
