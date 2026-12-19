"""Склейка базы модели и маршрута."""

from urllib.parse import urlsplit, urlunsplit


def join_model_url(base_url: str, path: str) -> str:
    """Склеивает базу и маршрут. Конечный сегмент v1 не повторяет первый сегмент маршрута.

    Query и fragment в базе не разбираются и склеиваются прежней конкатенацией.
    """

    base = base_url.rstrip("/")
    if path == "":
        return base
    route = path if path.startswith("/") else f"/{path}"
    if "?" in base or "#" in base:
        return f"{base}{route}"
    parts = urlsplit(base)
    base_path = parts.path
    if base_path.endswith("/v1") and (route == "/v1" or route.startswith("/v1/")):
        route = route[len("/v1") :]
    return urlunsplit((parts.scheme, parts.netloc, f"{base_path}{route}", "", ""))
