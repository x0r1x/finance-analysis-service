"""Профиль глоссария перекрывает общий пакет только для этого профиля."""

from types import SimpleNamespace

from finance_analysis.adapters.ml.cluster import HdbscanCluster
from finance_analysis.adapters.storage.parquet_io import PyarrowParquet
from finance_analysis.adapters.storage.store import LocalStore
from finance_analysis.adapters.vector.numpy_index import NumpyIndex
from finance_analysis.application.catalog import load_git_document
from finance_analysis.application.evaluation import Evaluator
from finance_analysis.application.examples import ExampleStore
from finance_analysis.application.glossary_store import GlossaryStore
from finance_analysis.application.learning import Learning
from finance_analysis.application.ports import Models
from finance_analysis.domain.book import Head
from finance_analysis.domain.glossary import with_profile
from finance_analysis.domain.glossary_release import package_of
from finance_analysis.settings import Settings


def _learning(tmp_path, **settings):
    store = LocalStore(tmp_path)
    glossary = GlossaryStore(store)
    learning = Learning(
        store,
        PyarrowParquet(),
        glossary,
        ExampleStore(store, PyarrowParquet(), NumpyIndex(), model=""),
        Models(),
        HdbscanCluster(),
        Settings(FAS_REDIS_URL="redis://unused", **settings),
    )
    return learning, glossary


def test_profile_overlay_beats_global_for_that_profile_only():
    document = load_git_document()
    document["glossaries"]["debt_service"].setdefault("scoped", {})["acme"] = {"hidden": {"en": ["Lender cash"]}}
    package = package_of(document)
    assert package.resolve("Lender cash") is None
    assert with_profile(package, document, "acme").resolve("Lender cash").concept == "debt_service"
    assert with_profile(package, document, "other").resolve("Lender cash") is None
    assert with_profile(package, document, None).resolve("Lender cash") is None
    # Занятый ключ другого понятия профиль не забирает, даже если метка целиком из него.
    document["glossaries"]["debt_service"]["scoped"]["acme"] = {"hidden": {"en": ["CFADS"]}}
    assert with_profile(package_of(document), document, "acme").resolve("CFADS").concept == "cfads"


async def test_label_search_sees_text_inside_a_parenthesis(tmp_path):
    glossary = _learning(tmp_path)[1]
    await glossary.bootstrap()
    texts = {item["text"] for item in (await glossary.labels("убыток"))["labels"]}
    assert "Операционная прибыль (убыток)" in texts


async def test_shadow_book_uses_the_profile_label():
    document = load_git_document()
    document["glossaries"]["debt_service"].setdefault("scoped", {})["acme"] = {"hidden": {"en": ["Lender cash"]}}
    package = package_of(document)
    head = Head("b", 1, "d", {"profile": "acme@1", "glossary": "g"})

    class Guard:
        async def read_all(self, job_id):
            return []

    class Svc:
        guard = Guard()

        def __init__(self) -> None:
            self.books = SimpleNamespace(read_head=self.read_head, dataset_rows=self.dataset_rows)

        async def read_head(self, job_id):
            return head, "t"

        async def dataset_rows(self, job_id, got, name):
            if name == "dim_row":
                return [
                    {
                        "kind": "fact",
                        "binding_key": "k",
                        "row_key": "k",
                        "label": "Lender cash",
                        "label_path_text": "Lender cash",
                        "model_id": "m",
                        "build_key": "b",
                        "check_row": False,
                    }
                ]
            if name == "fact_observation":
                return [{"row_key": "k", "value_status": "value", "value": "1"}]
            return []

    bindings, _rows = await Evaluator(Svc()).book("job", package, document=document, use_models=False)
    found = next(row for row in bindings if row["binding_key"] == "k")
    assert found["effective_concept"] == "debt_service"
