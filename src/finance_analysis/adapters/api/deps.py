"""Зависимость HTTP: сервис процесса из app.state."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from finance_analysis.application.service import FasService
from finance_analysis.domain.kernel import DependencyUnavailable


async def get_service(request: Request) -> FasService:
    current = request.app.state.service
    if current is None:
        raise DependencyUnavailable("сервис не собран")
    return current


ServiceDep = Annotated[FasService, Depends(get_service)]
