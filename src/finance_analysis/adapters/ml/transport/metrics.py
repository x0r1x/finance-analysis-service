"""Метрики вызовов серверов моделей."""

from prometheus_client import Counter, Gauge, Histogram

MODEL_CALLS = Counter(
    "fas_model_calls_total", "Вызовы серверов моделей", ["server", "outcome"]
)
MODEL_SECONDS = Histogram(
    "fas_model_seconds", "Латентность серверов моделей", ["server"]
)
BREAKER_STATE = Gauge(
    "fas_model_breaker_open", "Цепь сервера модели открыта (1) или нет (0)", ["server"]
)
RETRY_TOKENS = Gauge("fas_model_retry_budget", "Остаток бюджета повторов процесса")
