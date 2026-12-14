"""Корень конфигов рабочей копии или образа."""

from __future__ import annotations

from pathlib import Path


def configs_root() -> Path:
    """Возвращает каталог, в котором лежит `configs/concepts/core.yaml`.

    Обход родителей: в рабочей копии это корень репозитория, в образе —
    каталог, куда скопированы конфиги.
    """

    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "configs" / "concepts" / "core.yaml").is_file():
            return parent
    raise FileNotFoundError("Каталог конфигов не найден: нет configs/concepts/core.yaml.")
