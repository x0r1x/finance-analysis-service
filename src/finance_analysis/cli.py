"""CLI: storage sync, возврат задач из DLQ, калибратор, eval, shadow и задачи обучения (фаза 2b)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from finance_analysis.adapters.queue.jobs import TaskiqJobs
from finance_analysis.adapters.queue.processes.requeue import requeue_dlq
from finance_analysis.adapters.storage import build_storage, sync_stores
from finance_analysis.application.glossary import GlossaryStore
from finance_analysis.settings import Settings


def _settings_for(url: str) -> Settings:
    if url.startswith("file://"):
        path = url.removeprefix("file://")
        return Settings(
            FAS_DATA_DIR=path,
            FAS_S3_PREFIX="",
            FAS_S3_BUCKET=None,
            FAS_S3_ENDPOINT=None,
            FAS_S3_ACCESS_KEY=None,
            FAS_S3_SECRET_KEY=None,
            FAS_READ_ONLY=False,
        )
    if url.startswith("s3://"):
        rest = url.removeprefix("s3://")
        bucket, _, prefix = rest.partition("/")
        current = Settings()
        return Settings.model_validate(
            {
                **current.model_dump(by_alias=True),
                "FAS_S3_BUCKET": bucket,
                "FAS_S3_PREFIX": prefix,
                "FAS_READ_ONLY": False,
            }
        )
    raise SystemExit(f"неизвестный URL {url}")


async def _sync(source: str, destination: str, *, dry_run: bool, verify: bool) -> None:
    src = build_storage(_settings_for(source))
    dst = build_storage(_settings_for(destination))
    report = await sync_stores(src, dst, dry_run=dry_run, verify=verify)
    if report.get("dry_run"):
        print(f"план: {report['objects']} объектов, {report['bytes']} байт")
    print(report)


async def _export() -> None:
    settings = Settings()
    store = build_storage(settings)
    print(
        await GlossaryStore(
            store, model_type_max_labels=settings.model_type_max_labels
        ).export_patch(),
        end="",
    )


async def _restore_findings(job_id: str, analysis_id: str, op_id: str) -> None:
    """Явная команда. Старт сервиса и GET её не вызывают."""

    from finance_analysis.application.analyses import restore_findings_source
    from finance_analysis.application.operations import read_op

    store = build_storage(Settings())
    operation = await read_op(store, op_id)
    result = await restore_findings_source(store, job_id, analysis_id, operation)
    if result is None:
        print("признак не записан")
        raise SystemExit(1)
    print(
        json.dumps(
            {"analysis_id": analysis_id, "findings_complete": True}, ensure_ascii=False
        )
    )


async def _requeue(entry_id: str | None) -> None:
    settings = Settings()
    jobs = await TaskiqJobs.open(settings)
    try:
        await jobs.startup()
        report = await requeue_dlq(jobs.redis, jobs.store, jobs.kick, entry_id=entry_id)
    finally:
        await jobs.shutdown()
    print(report)


async def _close_service(service, support) -> None:
    from finance_analysis.adapters.ml import close_models

    errors: list[Exception] = []

    async def step(call) -> None:
        try:
            await call()
        except Exception as exc:  # noqa: BLE001 — закрываем остальные ресурсы и поднимаем первую ошибку
            errors.append(exc)

    await step(service.settle)
    if service.jobs is not None:
        await step(service.jobs.shutdown)
    await step(lambda: close_models(service.models))
    await step(service.builder.aclose)
    await step(support.close)
    if errors:
        raise errors[0]


async def _with_service(run):
    from finance_analysis.main import assemble

    service, support = await assemble(Settings())
    try:
        return await run(service)
    finally:
        await _close_service(service, support)


def _print(payload) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    )


async def _calibrator(command: str, version: str | None) -> None:
    async def run(service):
        if command == "train":
            return await service.calibrators.train(
                await service.examples.all_rows(),
                max_risk=service.settings.calibrator_max_risk,
            )
        if command == "activate":
            return await service.calibrators.activate(
                None if version in (None, "none") else version
            )
        return await service.calibrators.head()

    _print(await _with_service(run))


async def _eval(prune: str | None) -> None:
    from finance_analysis.application.evaluation import quality_of
    from finance_analysis.domain.periods import package_of

    async def run(service):
        state = await service.glossary.ensure()
        document = await service.glossary.document(state["active"])
        calibrator = await service.calibrators.active()
        report = await service.evaluator.run(
            package_of(document), calibrator=calibrator
        )
        books = report.pop("book_counts", [])
        report.pop("scores", None)
        if prune:
            report["pruned"] = await service.evaluator.pruned(
                document,
                [item for item in prune.split(",") if item],
                calibrator=calibrator,
            )
        report["glossary"] = state["active"]
        report["calibrator"] = service.calibrators.version
        report["quality"] = quality_of(report, books)
        return report

    _print(await _with_service(run))


async def _shadow(version: str) -> None:
    _print(await _with_service(lambda service: service.evaluator.shadow(version)))


async def _glossary_bootstrap() -> None:
    _print(await _with_service(lambda service: service.glossary.bootstrap()))


async def _learn(command: str) -> None:
    from finance_analysis.domain.periods import package_of

    async def run(service):
        state = await service.glossary.ensure()
        document = await service.glossary.document(state["active"])
        if command == "cluster":
            return await service.learning.cluster_unmapped(package_of(document))
        if command == "mine":
            return await service.learning.mine(package_of(document), document)
        return await service.learning.compact()

    _print(await _with_service(run))


def _check_config() -> None:
    from finance_analysis.application.financial_catalog import load_financial_catalog
    from finance_analysis.application.model_types import (
        load_coverage_document,
        load_model_types,
    )
    from finance_analysis.domain.calculation import (
        ImplementationContractError,
        check_registry,
        load_implementations,
    )
    from finance_analysis.domain.mapping import CatalogIntegrityError, ModelTypeInvalid

    try:
        catalog = load_model_types()
        financial = load_financial_catalog(model_types=catalog)
        load_implementations()
        check_registry(load_coverage_document()["metrics"])
    except (
        ModelTypeInvalid,
        CatalogIntegrityError,
        ImplementationContractError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    print(
        f"ok {catalog.version} fallbacks={len(catalog.row_fallbacks)} "
        f"catalog={financial.version} indicators={len(financial.indicators)}"
    )


def _dump_applicability(*, stdout: bool) -> None:
    """Пишет matrix.json в форме validate_applicability_matrix (или печатает с --stdout)."""

    from finance_analysis.application.model_types import (
        dump_applicability_matrix,
        write_applicability_matrix,
    )
    from finance_analysis.domain.mapping import ModelTypeInvalid

    try:
        if stdout:
            payload = dump_applicability_matrix()
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
            return
        path = write_applicability_matrix()
    except ModelTypeInvalid as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"wrote {path}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fas")
    sub = parser.add_subparsers(dest="command")
    storage = sub.add_parser("storage")
    storage_sub = storage.add_subparsers(dest="storage_command")
    sync = storage_sub.add_parser("sync")
    sync.add_argument("source")
    sync.add_argument("destination")
    sync.add_argument("--dry-run", action="store_true")
    sync.add_argument("--verify", action="store_true")
    glossary = sub.add_parser("glossary")
    glossary_sub = glossary.add_subparsers(dest="glossary_command")
    glossary_sub.add_parser(
        "bootstrap", help="опубликовать git-пакет как первый релиз, если головы нет"
    )
    export = glossary_sub.add_parser("export")
    export.add_argument("--since", action="store_true")
    shadow = glossary_sub.add_parser("shadow")
    shadow.add_argument("version")
    calibrator = sub.add_parser("calibrator")
    calibrator.add_argument("calibrator_command", choices=["train", "activate", "list"])
    calibrator.add_argument("version", nargs="?")
    evaluate = sub.add_parser("eval")
    evaluate.add_argument("eval_command", choices=["mapping"])
    evaluate.add_argument(
        "--prune", help="понятия через запятую для eval с удалённым понятием"
    )
    learn = sub.add_parser("learn")
    learn.add_argument("learn_command", choices=["cluster", "mine", "compact"])
    sub.add_parser("check-config")
    dump_applicability = sub.add_parser(
        "dump-applicability",
        help="записать configs/model_types/matrix.json из YAML (или --stdout)",
    )
    dump_applicability.add_argument(
        "--stdout",
        action="store_true",
        help="печатать JSON в stdout вместо записи matrix.json",
    )
    ops = sub.add_parser("ops")
    ops_sub = ops.add_subparsers(dest="ops_command")
    requeue = ops_sub.add_parser("requeue")
    requeue.add_argument("entry_id", nargs="?")
    restore = ops_sub.add_parser(
        "restore-findings",
        help="дописать findings_complete по телу операции, без пересчёта отчёта",
    )
    restore.add_argument("job_id")
    restore.add_argument("analysis_id")
    restore.add_argument("op_id")
    args = parser.parse_args(argv)
    if args.command == "storage" and args.storage_command == "sync":
        asyncio.run(
            _sync(
                args.source, args.destination, dry_run=args.dry_run, verify=args.verify
            )
        )
        return
    if args.command == "glossary" and args.glossary_command == "bootstrap":
        asyncio.run(_glossary_bootstrap())
        return
    if args.command == "glossary" and args.glossary_command == "export":
        asyncio.run(_export())
        return
    if args.command == "glossary" and args.glossary_command == "shadow":
        asyncio.run(_shadow(args.version))
        return
    if args.command == "calibrator":
        asyncio.run(_calibrator(args.calibrator_command, args.version))
        return
    if args.command == "eval":
        asyncio.run(_eval(args.prune))
        return
    if args.command == "learn":
        asyncio.run(_learn(args.learn_command))
        return
    if args.command == "check-config":
        _check_config()
        return
    if args.command == "dump-applicability":
        _dump_applicability(stdout=bool(args.stdout))
        return
    if args.command == "ops" and args.ops_command == "requeue":
        asyncio.run(_requeue(args.entry_id))
        return
    if args.command == "ops" and args.ops_command == "restore-findings":
        asyncio.run(_restore_findings(args.job_id, args.analysis_id, args.op_id))
        return
    parser.print_help()
    sys.exit(2)


if __name__ == "__main__":
    main()
