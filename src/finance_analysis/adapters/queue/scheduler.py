"""Точка входа fas-scheduler. Реализация в processes.scheduler."""

from finance_analysis.adapters.queue.processes.scheduler import (
    RedisRuntime,
    SchedulerLoop,
    TaskiqScheduler,
    build_scheduler,
    main,
    serve,
)

__all__ = [
    "RedisRuntime",
    "SchedulerLoop",
    "TaskiqScheduler",
    "build_scheduler",
    "main",
    "serve",
]


if __name__ == "__main__":
    main()
