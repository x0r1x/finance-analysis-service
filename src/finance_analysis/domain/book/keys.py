"""Ключи книги, канонический JSON и адрес ячейки."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from finance_analysis.domain.kernel import configs_root

FAS_VERSION = "0.23.0"
FAS_SCHEMA_VERSION = "1.1"
SEP = "›"


def _dictionaries_stamp(path: Path | None = None) -> str:
    """Короткий хеш dictionaries.yaml: правка маркеров меняет build_key после рестарта."""

    file = (
        configs_root() / "configs" / "glossary" / "dictionaries.yaml"
        if path is None
        else path
    )
    body = file.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(body).hexdigest()[:12]


# Поколение 12 отделяет выдачу новых ключей по сборкам. Суффикс — dictionaries.yaml.
FAS_PROJECTION_VERSION = f"12:{_dictionaries_stamp()}"

_WS = re.compile(r"\s+")


def norm(value: str) -> str:
    return _WS.sub(" ", value.casefold()).strip()


def binding_key(
    sheet: str,
    label_path: list[str],
    label: str,
    occurrence: int,
    *,
    issued_in: str | None = None,
) -> str:
    path = norm(" › ".join(label_path))
    material = SEP.join([norm(sheet), path, norm(label), str(occurrence)])
    # A manifest may survive a failed load without ever becoming head.
    # Distinct builds must not mint the same key from the same predecessor.
    if issued_in is not None:
        material = SEP.join([material, issued_in])
    return hashlib.sha1(material.encode("utf-8")).hexdigest()


def question_digest(kind: str, subject: str, scope: str) -> str:
    """sha1(kind › subject › scope). Стабилен между сборками (§5.10.5)."""

    return hashlib.sha1(SEP.join([kind, subject, scope]).encode()).hexdigest()


def build_key_for(
    job_id: str,
    summary_etag: str,
    projection_version: str = FAS_PROJECTION_VERSION,
) -> str:
    """sha256(job_id › summary_etag › fas_projection_version)[:16] (§4.2)."""

    material = SEP.join([job_id, summary_etag, projection_version])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def canonical_json(payload: dict) -> str:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


# поднять, если правка кода меняет производные таблицы
DERIVE_SCHEMA = "2"


def derive_key_for(
    *,
    state_seq: int,
    glossary_version: str,
    taxonomy_version: str,
    calibrator_version: str,
    embed_model: str,
    rerank_model: str,
    clm_model: str,
    profile_version: str,
    derive_schema: str | None = None,
    model_types_version: str = "none",
    model_type_seq: int = 0,
    sheet_roles_version: str = "none",
) -> str:
    """Возвращает ключ производного состояния.

    `derive_schema` — ручная отметка. Без аргумента берётся `DERIVE_SCHEMA`
    в момент вызова. Остальные аргументы — входы ключа.
    """

    payload = {
        "state_seq": state_seq,
        "glossary_version": glossary_version,
        "taxonomy_version": taxonomy_version,
        "calibrator_version": calibrator_version,
        "embed_model": embed_model,
        "rerank_model": rerank_model,
        "clm_model": clm_model,
        "profile_version": profile_version,
        "derive_schema": DERIVE_SCHEMA if derive_schema is None else derive_schema,
        "model_types_version": model_types_version,
        "model_type_seq": model_type_seq,
        "sheet_roles_version": sheet_roles_version,
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def excel_col(number: int) -> str:
    if number < 1:
        raise ValueError("колонка Excel нумеруется с 1")
    letters = ""
    n = number
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def cell_id(sheet: str, col: int, row: int) -> str:
    return f"{sheet}!{excel_col(col)}{row}"


def parse_decimal_text(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    try:
        return Decimal(text.replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def utc_now() -> datetime:
    return datetime.now(tz=UTC)
