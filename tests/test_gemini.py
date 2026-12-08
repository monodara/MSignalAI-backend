import asyncio
import types

import pytest
from google.genai import errors

from app.services import gemini_formatter as gf


def api_error(code, message="error"):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": "X"}})


class FakeModels:
    """Replays a list of outcomes; the last one repeats."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def fake_gemini(monkeypatch):
    def install(*outcomes):
        models = FakeModels(*outcomes)
        monkeypatch.setattr(gf, "client", types.SimpleNamespace(aio=types.SimpleNamespace(models=models)))
        monkeypatch.setattr(gf, "RETRY_DELAYS_SECONDS", (0.0, 0.0))
        return models
    return install


def test_error_classification():
    daily = api_error(429, "Quota exceeded, quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    assert gf.is_quota_exhausted(daily) and not gf.is_transient_gemini_error(daily)
    assert gf.is_transient_gemini_error(api_error(429, "per minute")) is True
    assert gf.is_transient_gemini_error(api_error(503)) is True
    assert gf.is_transient_gemini_error(api_error(400)) is False


def test_retry_then_success(fake_gemini):
    ok = types.SimpleNamespace(parsed=[], text="[]")
    models = fake_gemini(api_error(503), api_error(503), ok)
    assert asyncio.run(gf.generate_content_with_retry(model="m")) is ok
    assert len(models.calls) == 3


def test_no_retry_for_client_errors_or_daily_quota(fake_gemini):
    for error in (api_error(400), api_error(429, "GenerateRequestsPerDay")):
        models = fake_gemini(error)
        with pytest.raises(errors.APIError):
            asyncio.run(gf.generate_content_with_retry(model="m"))
        assert len(models.calls) == 1


def test_fast_thinking_only_for_gemini_3():
    assert gf.fast_thinking_config("gemini-3-flash-preview") == {"thinking_config": {"thinking_level": "low"}}
    assert gf.fast_thinking_config("gemini-2.5-flash") == {}


ARTICLES = [
    {"source": "a", "url": "https://a.test", "published_at": "2026-12-01"},
    {"source": "b", "url": "https://b.test", "published_at": "2026-12-02"},
]


def test_events_are_matched_to_articles_by_index():
    events = gf.attach_article_metadata(
        [
            {"article_index": 1, "headline": "first from b"},
            {"article_index": 1, "headline": "second from b"},
            {"article_index": 0, "headline": "from a"},
        ],
        ARTICLES,
    )
    assert [e["raw_sources"][0]["url"] for e in events] == ["https://b.test", "https://b.test", "https://a.test"]
    assert all(e["id"] and "article_index" not in e for e in events)
    assert len({e["id"] for e in events}) == 3


@pytest.mark.parametrize("index", [None, 7, -1, True, "1"])
def test_events_with_invalid_index_get_no_source(index):
    event = {"headline": "x"} if index is None else {"article_index": index, "headline": "x"}
    [result] = gf.attach_article_metadata([event], ARTICLES)
    assert result["raw_sources"] == [] and result["timestamp"] is None


def test_unexpected_items_are_skipped():
    assert gf.attach_article_metadata(["junk", 3], ARTICLES) == []


def test_format_news_raises_on_api_error_instead_of_returning_empty(fake_gemini):
    from fastapi import HTTPException

    fake_gemini(api_error(503))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(gf.format_news_with_gemini([{"title": "t", "content": "c"}], "MSFT"))
    assert exc.value.status_code == 503


def test_format_news_accepts_an_empty_result(fake_gemini):
    models = fake_gemini(types.SimpleNamespace(parsed=[], text="[]"))
    assert asyncio.run(gf.format_news_with_gemini([{"title": "t", "content": "c"}], "MSFT")) == []
    prompt = models.calls[0]["config"]["system_instruction"]
    assert "unrelated" in prompt
