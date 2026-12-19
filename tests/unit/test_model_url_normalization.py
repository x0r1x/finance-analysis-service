"""Склейка базы модели и маршрута через настоящий loopback.

Ожидаемые пути записаны литералами. Сервер не переписывает request target
и отвечает 404 на всё, что не перечислено заранее.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from finance_analysis.adapters.ml import build_models, close_models
from finance_analysis.application.explain import narrate
from finance_analysis.domain.kernel import Deadline, ModelDegraded
from finance_analysis.settings import Settings

_ENV = (
    "EMBED_BASE_URL",
    "EMBED_MODEL",
    "EMBED_API_KEY",
    "RERANK_BASE_URL",
    "RERANK_MODEL",
    "RERANK_API_KEY",
    "RERANK_DIALECT",
    "CLM_BASE_URL",
    "CLM_MODEL",
    "CLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_API_KEY",
    "TLS_CERT_PATH",
)

# Путь базы, затем литералы LLM / embed / rerank cohere. Не вычислять склейкой.
_MATRIX = [
    ("root", "", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
    ("slash", "/", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
    ("v1", "/v1", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
    ("v1-slash", "/v1/", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
    (
        "openai",
        "/openai",
        "/openai/v1/chat/completions",
        "/openai/v1/embeddings",
        "/openai/v1/rerank",
    ),
    (
        "openai-slash",
        "/openai/",
        "/openai/v1/chat/completions",
        "/openai/v1/embeddings",
        "/openai/v1/rerank",
    ),
    (
        "openai-v1",
        "/openai/v1",
        "/openai/v1/chat/completions",
        "/openai/v1/embeddings",
        "/openai/v1/rerank",
    ),
    (
        "openai-v1-slash",
        "/openai/v1/",
        "/openai/v1/chat/completions",
        "/openai/v1/embeddings",
        "/openai/v1/rerank",
    ),
    (
        "v10",
        "/gateway/v10",
        "/gateway/v10/v1/chat/completions",
        "/gateway/v10/v1/embeddings",
        "/gateway/v10/v1/rerank",
    ),
    (
        "v10-slash",
        "/gateway/v10/",
        "/gateway/v10/v1/chat/completions",
        "/gateway/v10/v1/embeddings",
        "/gateway/v10/v1/rerank",
    ),
    (
        "inner-v1",
        "/v1/proxy",
        "/v1/proxy/v1/chat/completions",
        "/v1/proxy/v1/embeddings",
        "/v1/proxy/v1/rerank",
    ),
    (
        "inner-v1-slash",
        "/v1/proxy/",
        "/v1/proxy/v1/chat/completions",
        "/v1/proxy/v1/embeddings",
        "/v1/proxy/v1/rerank",
    ),
    (
        "myv1",
        "/myv1",
        "/myv1/v1/chat/completions",
        "/myv1/v1/embeddings",
        "/myv1/v1/rerank",
    ),
    (
        "myv1-slash",
        "/myv1/",
        "/myv1/v1/chat/completions",
        "/myv1/v1/embeddings",
        "/myv1/v1/rerank",
    ),
    (
        "prefix-case",
        "/OpenAI",
        "/OpenAI/v1/chat/completions",
        "/OpenAI/v1/embeddings",
        "/OpenAI/v1/rerank",
    ),
    (
        "segment-case",
        "/gateway/V1",
        "/gateway/V1/v1/chat/completions",
        "/gateway/V1/v1/embeddings",
        "/gateway/V1/v1/rerank",
    ),
    (
        "kept-case",
        "/OpenAI/v1",
        "/OpenAI/v1/chat/completions",
        "/OpenAI/v1/embeddings",
        "/OpenAI/v1/rerank",
    ),
]

_CLM = [
    ("systemone", "/v1/systemone", "/v1/systemone"),
    ("systemone-slash", "/v1/systemone/", "/v1/systemone"),
    ("decisions", "/proxy/v1/decisions", "/proxy/v1/decisions"),
    ("decisions-slash", "/proxy/v1/decisions/", "/proxy/v1/decisions"),
]

_TEI = [
    ("root", "", "/rerank"),
    ("slash", "/", "/rerank"),
    ("proxy-v1", "/proxy/v1", "/proxy/v1/rerank"),
    ("proxy-v1-slash", "/proxy/v1/", "/proxy/v1/rerank"),
    ("base-v1", "/v1", "/v1/rerank"),
    ("base-v1-slash", "/v1/", "/v1/rerank"),
]

_PHRASE = '{"summary":"Число факторов — {drivers}"}'
_DIGIT_PHRASE = '{"summary":"Число факторов — 5"}'


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        self.server.seen.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "api_key": self.headers.get("X-API-Key"),
                "body": raw,
            }
        )
        status, payload = self.server.routes.get(self.path, (404, {}))
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args) -> None:
        return


class _Loopback(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.routes: dict[str, tuple[int, object]] = {}
        self.seen: list[dict] = []


@pytest.fixture
def model_server():
    server = _Loopback()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _origin(server: _Loopback) -> str:
    host, port = server.server_address
    return f"http://{host}:{port}"


def _url(origin: str, path: str) -> str:
    return f"{origin}{path}" if path else origin


def _settings(monkeypatch, **env: str) -> Settings:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)


def _allow(server: _Loopback, path: str, payload: object) -> None:
    server.routes[path] = (200, payload)


async def _check(
    server: _Loopback, call, path: str, *, api_key, authorization, body: dict
) -> str:
    start = len(server.seen)
    try:
        await call()
    except ModelDegraded as exc:
        seen = server.seen[-1]["path"] if len(server.seen) > start else None
        return f"{exc.stage} {exc.reason} path={seen} expected={path}"
    if len(server.seen) != start + 1:
        return f"calls={len(server.seen) - start} expected={path}"
    record = server.seen[-1]
    problems = []
    if record["path"] != path:
        problems.append(f"path={record['path']} expected={path}")
    if record["api_key"] != api_key or record["authorization"] != authorization:
        problems.append(
            f"api_key={record['api_key']!r} authorization={record['authorization']!r}"
        )
    if record["api_key"] and record["authorization"]:
        problems.append("both auth headers")
    parsed = json.loads(record["body"])
    for key, value in body.items():
        if parsed.get(key) != value:
            problems.append(f"body.{key}={parsed.get(key)!r}")
    return "; ".join(problems)


@pytest.mark.parametrize(
    ("base_path", "llm_path", "embed_path", "rerank_path"),
    [row[1:] for row in _MATRIX],
    ids=[row[0] for row in _MATRIX],
)
async def test_versioned_routes_overlap_only_a_full_v1_segment(
    model_server, monkeypatch, base_path, llm_path, embed_path, rerank_path
):
    origin = _origin(model_server)
    base = _url(origin, base_path)
    _allow(model_server, llm_path, {"choices": [{"message": {"content": "ok"}}]})
    _allow(model_server, embed_path, {"data": [{"index": 0, "embedding": [0.25]}]})
    _allow(
        model_server, rerank_path, {"results": [{"index": 0, "relevance_score": 0.5}]}
    )
    models = build_models(
        _settings(
            monkeypatch,
            EMBED_BASE_URL=base,
            EMBED_MODEL="embed-test",
            EMBED_API_KEY="embed-test",
            RERANK_BASE_URL=base,
            RERANK_MODEL="rerank-test",
            RERANK_API_KEY="rerank-test",
            RERANK_DIALECT="cohere",
            LLM_BASE_URL=base,
            LLM_MODEL="llm-test",
            LLM_API_KEY="llm-test",
        )
    )
    deadline = Deadline.after_ms(5000)
    try:
        problems = [
            await _check(
                model_server,
                lambda: models.llm.complete(
                    [{"role": "user", "content": "выручка"}], deadline=deadline
                ),
                llm_path,
                api_key=None,
                authorization="Bearer llm-test",
                body={
                    "model": "llm-test",
                    "temperature": 0,
                    "messages": [{"role": "user", "content": "выручка"}],
                },
            ),
            await _check(
                model_server,
                lambda: models.embed.embed(["выручка"], deadline=deadline),
                embed_path,
                api_key="embed-test",
                authorization=None,
                body={"model": "embed-test", "input": ["выручка"]},
            ),
            await _check(
                model_server,
                lambda: models.rerank.rerank(
                    "маржа", ["выручка"], deadline=deadline, top_n=1
                ),
                rerank_path,
                api_key="rerank-test",
                authorization=None,
                body={
                    "model": "rerank-test",
                    "query": "маржа",
                    "documents": ["выручка"],
                    "top_n": 1,
                },
            ),
        ]
    finally:
        await close_models(models)
    assert [item for item in problems if item] == []


@pytest.mark.parametrize(
    ("base_path", "expected"), [row[1:] for row in _CLM], ids=[row[0] for row in _CLM]
)
async def test_clm_keeps_its_full_route(model_server, monkeypatch, base_path, expected):
    origin = _origin(model_server)
    _allow(
        model_server,
        expected,
        {
            "answers": {
                "concept": {
                    "choice": "cfads",
                    "probabilities": {"cfads": 0.7, "none": 0.3},
                }
            }
        },
    )
    question = {"concept": {"criteria": {"cfads": "", "none": ""}}}
    models = build_models(
        _settings(
            monkeypatch,
            CLM_BASE_URL=_url(origin, base_path),
            CLM_MODEL="clm-test",
            CLM_API_KEY="clm-test",
        )
    )
    deadline = Deadline.after_ms(5000)
    try:
        problem = await _check(
            model_server,
            lambda: models.clm.choose("состояние", question, deadline=deadline),
            expected,
            api_key=None,
            authorization="Bearer clm-test",
            body={"model": "clm-test", "state": "состояние", "questions": question},
        )
    finally:
        await close_models(models)
    assert problem == ""


@pytest.mark.parametrize(
    ("base_path", "expected"), [row[1:] for row in _TEI], ids=[row[0] for row in _TEI]
)
async def test_tei_appends_rerank_without_a_version(
    model_server, monkeypatch, base_path, expected
):
    origin = _origin(model_server)
    _allow(model_server, expected, [{"index": 0, "score": 0.4}])
    models = build_models(
        _settings(
            monkeypatch,
            RERANK_BASE_URL=_url(origin, base_path),
            RERANK_MODEL="rerank-test",
            RERANK_API_KEY="rerank-test",
            RERANK_DIALECT="tei",
        )
    )
    deadline = Deadline.after_ms(5000)
    try:
        problem = await _check(
            model_server,
            lambda: models.rerank.rerank(
                "маржа", ["выручка"], deadline=deadline, top_n=1
            ),
            expected,
            api_key="rerank-test",
            authorization=None,
            body={"query": "маржа", "texts": ["выручка"], "raw_scores": False},
        )
        parsed = json.loads(model_server.seen[-1]["body"]) if model_server.seen else {}
    finally:
        await close_models(models)
    assert problem == ""
    assert "model" not in parsed


@pytest.mark.parametrize("api_key", ["", None], ids=["empty", "unset"])
@pytest.mark.parametrize(
    ("base_path", "llm_path", "embed_path", "rerank_path"),
    [
        ("", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
        ("/v1", "/v1/chat/completions", "/v1/embeddings", "/v1/rerank"),
    ],
    ids=["root", "v1"],
)
async def test_empty_keys_send_neither_auth_header(
    model_server, monkeypatch, api_key, base_path, llm_path, embed_path, rerank_path
):
    origin = _origin(model_server)
    base = _url(origin, base_path)
    clm_path = "/v1/systemone"
    _allow(model_server, llm_path, {"choices": [{"message": {"content": "ok"}}]})
    _allow(model_server, embed_path, {"data": [{"index": 0, "embedding": [0.25]}]})
    _allow(
        model_server, rerank_path, {"results": [{"index": 0, "relevance_score": 0.5}]}
    )
    _allow(
        model_server,
        clm_path,
        {
            "answers": {
                "concept": {"choice": "cfads", "probabilities": {"cfads": 1, "none": 0}}
            }
        },
    )
    env = {
        "EMBED_BASE_URL": base,
        "EMBED_MODEL": "embed-test",
        "RERANK_BASE_URL": base,
        "RERANK_MODEL": "rerank-test",
        "RERANK_DIALECT": "cohere",
        "LLM_BASE_URL": base,
        "LLM_MODEL": "llm-test",
        "CLM_BASE_URL": _url(origin, clm_path),
        "CLM_MODEL": "clm-test",
    }
    if api_key is not None:
        env["EMBED_API_KEY"] = api_key
        env["RERANK_API_KEY"] = api_key
        env["LLM_API_KEY"] = api_key
        env["CLM_API_KEY"] = api_key
    models = build_models(_settings(monkeypatch, **env))
    deadline = Deadline.after_ms(5000)
    question = {"concept": {"criteria": {"cfads": "", "none": ""}}}
    try:
        problems = [
            await _check(
                model_server,
                lambda: models.embed.embed(["выручка"], deadline=deadline),
                embed_path,
                api_key=None,
                authorization=None,
                body={"model": "embed-test"},
            ),
            await _check(
                model_server,
                lambda: models.rerank.rerank(
                    "маржа", ["выручка"], deadline=deadline, top_n=1
                ),
                rerank_path,
                api_key=None,
                authorization=None,
                body={"query": "маржа"},
            ),
            await _check(
                model_server,
                lambda: models.clm.choose("состояние", question, deadline=deadline),
                clm_path,
                api_key=None,
                authorization=None,
                body={"model": "clm-test"},
            ),
            await _check(
                model_server,
                lambda: models.llm.complete(
                    [{"role": "user", "content": "выручка"}], deadline=deadline
                ),
                llm_path,
                api_key=None,
                authorization=None,
                body={"model": "llm-test"},
            ),
        ]
    finally:
        await close_models(models)
    assert [item for item in problems if item] == []


async def test_llm_404_on_v1_base_is_model_degraded(model_server, monkeypatch):
    origin = _origin(model_server)
    models = build_models(
        _settings(
            monkeypatch,
            LLM_BASE_URL=_url(origin, "/v1"),
            LLM_MODEL="llm-test",
            LLM_API_KEY="llm-test",
        )
    )
    try:
        with pytest.raises(ModelDegraded) as caught:
            await models.llm.complete(
                [{"role": "user", "content": "выручка"}],
                deadline=Deadline.after_ms(5000),
            )
    finally:
        await close_models(models)
    assert (caught.value.stage, caught.value.reason, model_server.seen[-1]["path"]) == (
        "llm",
        "http_404",
        "/v1/chat/completions",
    )
    assert model_server.seen[-1]["authorization"] == "Bearer llm-test"
    assert model_server.seen[-1]["api_key"] is None


async def _narrate(model_server, monkeypatch, base_path: str, content: str | None):
    origin = _origin(model_server)
    if content is not None:
        _allow(
            model_server,
            "/v1/chat/completions",
            {"choices": [{"message": {"content": content}}]},
        )
    models = build_models(
        _settings(
            monkeypatch,
            LLM_BASE_URL=_url(origin, base_path),
            LLM_MODEL="llm-test",
            LLM_API_KEY="llm-test",
        )
    )
    item = {"id": "summary", "code": "impact_completed", "params": {"drivers": 0}}
    try:
        result = await narrate(models.llm, [item], Deadline.after_ms(5000))
    finally:
        await close_models(models)
    return result, item


async def test_narrate_accepts_phrase_on_root_base(model_server, monkeypatch):
    result, item = await _narrate(model_server, monkeypatch, "", _PHRASE)
    body = json.loads(model_server.seen[0]["body"])
    assert result == {"summary": "Число факторов — 0"}
    assert item["params"] == {"drivers": 0}
    assert [row["path"] for row in model_server.seen] == ["/v1/chat/completions"]
    assert body["model"] == "llm-test" and body["temperature"] == 0
    assert "drivers" in body["messages"][0]["content"]
    assert "0" not in body["messages"][0]["content"]


async def test_narrate_accepts_phrase_on_v1_base(model_server, monkeypatch):
    result, item = await _narrate(model_server, monkeypatch, "/v1", _PHRASE)
    assert (result, item["params"], [row["path"] for row in model_server.seen]) == (
        {"summary": "Число факторов — 0"},
        {"drivers": 0},
        ["/v1/chat/completions"],
    )


async def test_narrate_404_on_corrected_v1_path_keeps_template(
    model_server, monkeypatch
):
    result, item = await _narrate(model_server, monkeypatch, "/v1/", None)
    assert (result, item["params"], [row["path"] for row in model_server.seen]) == (
        {"summary": "impact_completed: drivers=0"},
        {"drivers": 0},
        ["/v1/chat/completions"],
    )


async def test_narrate_rejects_phrase_with_a_digit(model_server, monkeypatch):
    result, item = await _narrate(model_server, monkeypatch, "/v1", _DIGIT_PHRASE)
    assert (result, item["params"], [row["path"] for row in model_server.seen]) == (
        {"summary": "impact_completed: drivers=0"},
        {"drivers": 0},
        ["/v1/chat/completions"],
    )
