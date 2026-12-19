"""register_tasks ставит ровно восемь имён задач, байт в байт."""

from types import SimpleNamespace

from finance_analysis.adapters.queue.jobs import register_tasks
from finance_analysis.adapters.queue.names import (
    CLUSTER_TASK,
    COMPACT_TASK,
    GC_TASK,
    MINE_TASK,
    RECALIBRATE_TASK,
    RECONCILE_TASK,
    RUN_TASK,
    SWEEP_TRACES_TASK,
)

_EIGHT = (
    "fas.run",
    "fas.cluster_unmapped",
    "fas.glossary_mine",
    "fas.compact_learning",
    "fas.recalibrate",
    "fas.gc_builds",
    "fas.reconcile_operations",
    "fas.sweep_traces",
)


def test_task_names_are_the_eight_strings() -> None:
    assert (
        RUN_TASK,
        GC_TASK,
        RECONCILE_TASK,
        SWEEP_TRACES_TASK,
        CLUSTER_TASK,
        MINE_TASK,
        COMPACT_TASK,
        RECALIBRATE_TASK,
    ) == (
        "fas.run",
        "fas.gc_builds",
        "fas.reconcile_operations",
        "fas.sweep_traces",
        "fas.cluster_unmapped",
        "fas.glossary_mine",
        "fas.compact_learning",
        "fas.recalibrate",
    )


def test_register_tasks_registers_exactly_those_eight_names() -> None:
    class Broker:
        def __init__(self) -> None:
            self.names: list[str] = []

        def register_task(self, function, task_name, **kwargs) -> None:
            del function, kwargs
            self.names.append(task_name)

    broker = Broker()
    register_tasks(
        broker, schedules=False, cron="0 3 * * *", settings=SimpleNamespace()
    )
    assert tuple(broker.names) == _EIGHT
    assert len(set(broker.names)) == 8
