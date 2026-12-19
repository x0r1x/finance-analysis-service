"""Корень конфигов рабочей копии или образа."""

from __future__ import annotations

from pathlib import Path


def configs_root(start: Path | None = None) -> Path:
    """Возвращает каталог, в котором лежит `configs/concepts/core.yaml`.

    Обход от `start` (по умолчанию этот файл) вверх по родителям. В рабочей
    копии это корень репозитория, в образе — каталог, куда скопированы конфиги.
    """

    here = (Path(__file__) if start is None else start).resolve()
    candidates = (here, *here.parents) if here.is_dir() else here.parents
    for parent in candidates:
        if (parent / "configs" / "concepts" / "core.yaml").is_file():
            return parent
    raise FileNotFoundError(
        "Каталог конфигов не найден: нет configs/concepts/core.yaml."
    )
