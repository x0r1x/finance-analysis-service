from __future__ import annotations

from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.service.context import log_stage_skipped
from finance_analysis.domain.book import (
    Actor,
)
from finance_analysis.domain.kernel import (
    NotFound,
)


async def infer_mapping(self, job_id: str, actor: Actor, *, queue: str) -> Accepted:
    """Ставит подбор сопоставления книги в очередь и возвращает операцию.

    `job_id` — книга. `actor` — пользователь и клиент, от имени которых
    записывается операция. `queue` — имя очереди Taskiq. Метод не считает
    сопоставление сам. Воркер выполняет шаг и обновляет метку живости
    `fas:op:{id}:hb`. Возвращает `Accepted`: тело операции `mapping.infer`.
    HTTP-слой отвечает 202. Если очередь не настроена, метод поднимает
    `dependency_unavailable`. Если книга не загружена, воркер закрывает
    операцию со статусом `failed`.
    """

    return await self._submit(
        "mapping.infer",
        queue,
        actor,
        {"stage": "mapping.infer", "stage_args": {"job_id": job_id}, "job_id": job_id},
    )


async def perform_mapping_infer(self, job_id: str, op_id: str | None = None) -> dict:
    """Подбирает сопоставление загруженной книги и возвращает ключи сборки.

    `job_id` — книга. `op_id` — операция `mapping.infer`, если подбор
    идёт из очереди. Метод сначала проверяет, что операция ещё
    выполняется и не отменена. Если проверка зависших операций уже
    закрыла её или клиент поставил отмену, метод не берёт замок и не
    переписывает книгу. Возвращает `{"skipped": True}`. Воркер
    записывает это как пропуск, а не как успех. Если операция ещё
    выполняется, а флаг отмены уже стоит, метод закрывает её как
    `cancelled`.

    Дальше метод держит замок книги, чтобы два подбора одной книги не
    писали голову одновременно. Если голова не найдена, метод поднимает
    ошибку `not_found` с текстом «книга не загружена». Иначе
    пересчитывает производные строки и возвращает `build_key` и
    `derive_key`. Успех операции записывает воркер.
    """

    if op_id and not await self._glossary_writable(op_id):
        await self._close_cancelled_glossary(op_id)
        log_stage_skipped(job_id, "mapping", op_id)
        return {"skipped": True}
    async with self.support.lock(f"book:{job_id}", self.settings.lock_ttl_ms) as held:
        head, token = await self.books.read_head(job_id)
        if head is None:
            raise NotFound("книга не загружена")
        fresh = await self._fold_derived(job_id, head, token, held.fence)
    return {"build_key": fresh.build_key, "derive_key": fresh.derive_key}
