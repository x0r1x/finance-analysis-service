"""Точка входа fas-worker. Реализация в processes.worker."""

from finance_analysis.adapters.queue.processes.worker import main, serve

__all__ = ["main", "serve"]


if __name__ == "__main__":
    main()
