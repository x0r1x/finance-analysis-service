"""Диалекты rerank: cohere (Cohere v2 / Jina / vLLM) и tei (HF TEI)."""


def rerank_request(
    dialect: str, model: str, query: str, documents: list[str], top_n: int
) -> tuple[str, dict, str]:
    """Путь, тело и ключ оценки. Ответ клиент приводит к [(index, score)]."""

    if dialect == "tei":
        return (
            "/rerank",
            {"query": query, "texts": documents, "raw_scores": False},
            "score",
        )
    payload = {
        "model": model,
        "query": query,
        "documents": documents,
        "top_n": min(top_n, len(documents)),
    }
    return "/v1/rerank", payload, "relevance_score"
