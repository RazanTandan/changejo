"""V3 normalization: what the standard normalization keeps, the "ignore letter
case" option, and the text before normalization in the preview."""

import random
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.db.models import ExtractionMode
from app.main import create_app
from app.services.comparison import (
    NO_OPTIONS,
    ComparisonOptions,
    options_from_json,
    options_to_json,
    validate_options,
)
from app.services.content import process_content
from app.services.errors import ValidationFailedError
from app.services.extraction_config import ExtractionConfig
from app.services.extraction_runner import ExtractionRunner
from app.services.fingerprint import content_hash
from app.services.ignore_rules import IgnoreRule
from app.services.normalization import fold_case, normalize_text
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, get_json
from app.tests.test_comparison_settings import latest_observation, patch

CASE = ComparisonOptions(ignore_case=True)
FULL = ExtractionConfig()
CSS = ExtractionConfig(ExtractionMode.HTML_CSS_SELECTOR, "main")
JSON_FULL = ExtractionConfig(ExtractionMode.JSON_FULL)

# Meaningful values: every one must survive the standard normalization and,
# apart from letter case, the "ignore letter case" option.
MEANINGFUL = [
    "Price: $1,299.99 (was $1,499.00), -15 %",
    "€ 1.299,00 / £999 / ¥120000 / 0.000001 BTC",
    "Released 2026-12-28T10:41:07Z; 28/12/2026; 12/28/26; 28 Dec 2026",
    "Temperature: -3.5 °C, +2 °F, 1e-9, 0x1F, ½, x², 3rd",
    "https://example.com/a/b?x=1&y=%20#frag mailto:a@b.c",
    "Version v3.14.0rc1 — build #4521; SHA 9f86d08",
    "Punctuation: ! ? . , ; : ' \" ( ) [ ] { } < > / \\ | @ # $ % ^ & * - _ + = ~ `",
    "Line 3\nLine 1\nLine 2",
    "a | b | c\n\nd | e | f",
]


def run(
    body: bytes,
    config: ExtractionConfig = FULL,
    options: ComparisonOptions = NO_OPTIONS,
    *,
    rules: tuple[IgnoreRule, ...] = (),
    keep_raw: bool = False,
) -> Any:
    return process_content(
        body,
        "utf-8",
        config,
        max_chars=500_000,
        max_matches=100,
        rules=rules,
        options=options,
        keep_raw=keep_raw,
    )


def html(text: str) -> bytes:
    lines = "".join(f"<p>{line}</p>" for line in text.split("\n"))
    return f"<html><body><main>{lines}</main></body></html>".encode()


# --- the standard normalization ---------------------------------------------------


@pytest.mark.parametrize("content", MEANINGFUL)
def test_standard_normalization_keeps_meaningful_values(content: str) -> None:
    assert normalize_text(content) == content


@pytest.mark.parametrize("content", MEANINGFUL)
def test_formatting_noise_around_meaningful_values_is_removed(content: str) -> None:
    noisy = (
        "  " + content.replace(" ", "\u00a0 ").replace("\n", "\r\n\r\n\r\n") + "\u200b\ufeff\t\n"
    )
    expected = re.sub(r"\n+", "\n\n", content)  # at most one blank line in a row
    assert normalize_text(noisy) == expected


def test_the_documented_steps_run_in_order() -> None:
    # Removing the zero-width space (step 2) brings "e" and its accent together;
    # NFC (step 4) runs after it, so they compose; then spaces are collapsed
    # (step 5) and blank lines limited (step 6).
    raw = "\r\n\r\n e\u200b\u0301t\u00e9\u00a0\u00a0 ok \r\n\r\n\r\n\r\nnext\r"
    assert normalize_text(raw) == "\u00e9t\u00e9 ok\n\nnext"


# --- ignore letter case -------------------------------------------------------------


def test_folding_makes_case_differences_equal() -> None:
    assert fold_case("Sold out") == fold_case("SOLD OUT") == fold_case("sold Out") == "sold out"
    assert fold_case("Straße") == fold_case("STRASSE")  # stronger than lower()


@pytest.mark.parametrize("content", MEANINGFUL)
def test_folding_keeps_everything_but_letter_case(content: str) -> None:
    folded = fold_case(content)
    assert folded == content.lower()  # these samples have no special case rules
    not_letters = [ch for ch in content if not ch.isalpha()]
    assert [ch for ch in folded if not ch.isalpha()] == not_letters
    assert folded.split("\n") == [line.lower() for line in content.split("\n")]


def test_folded_text_stays_normalized() -> None:
    # \u01f0 (j with caron) and \u0390 fold to a letter plus a combining mark
    # that NFC composes again.
    alphabet = (
        "aAeE\u00df\u1e9e\u0130\u0131\u03a3\u03c3\u03c2\u01c5\ufb01\u01f0\u0390 \n\u0301\u0307"
    )
    rng = random.Random(42)
    for _ in range(2000):
        text = normalize_text("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 10))))
        folded = fold_case(text)
        assert normalize_text(folded) == folded, ascii(text)
        assert fold_case(folded) == folded, ascii(text)


def test_the_option_changes_the_compared_text_only() -> None:
    content = run(html("Status: SOLD OUT\nPrice: 89.99 EUR"), options=CASE)
    assert content.text == "Status: SOLD OUT\n\nPrice: 89.99 EUR"
    assert content.comparison_text == "status: sold out\n\nprice: 89.99 eur"
    assert content.content_hash == content_hash(content.comparison_text)
    other = run(html("Status: Sold Out\nPrice: 89.99 EUR"), options=CASE)
    assert other.content_hash == content.content_hash
    price = run(html("Status: Sold Out\nPrice: 79.99 EUR"), options=CASE)
    assert price.content_hash != content.content_hash


def test_folded_text_is_bounded_like_the_text() -> None:
    # Folding can make text longer ("\u00df" -> "ss"); the limit still holds.
    body = html("\u00df" * 50)
    content = process_content(body, "utf-8", FULL, max_chars=60, max_matches=10, options=CASE)
    assert content.text == "\u00df" * 50
    assert content.comparison_text == "s" * 60
    assert content.content_hash == content_hash(content.comparison_text)


def test_folding_needs_nfc_again() -> None:
    assert "\u01f0".casefold() == "j\u030c"  # folding alone leaves it uncomposed
    assert fold_case("\u01f0") == "\u01f0"


def test_without_the_option_case_counts() -> None:
    a = run(html("SOLD OUT"))
    b = run(html("Sold out"))
    assert a.comparison_text == a.text == "SOLD OUT"
    assert a.content_hash != b.content_hash


def test_the_option_applies_after_the_ignore_rules() -> None:
    body = b"<main><p class='t'>Updated 10:41</p><p>IN STOCK</p></main>"
    content = run(body, CSS, CASE, rules=(IgnoreRule("css", ".t"),))
    assert content.text == "Updated 10:41\n\nIN STOCK"
    assert content.comparison_text == "in stock"
    assert content.ignore_counts == (1,)


def test_json_is_never_folded() -> None:
    body = b'{"status": "SOLD OUT"}'
    with pytest.raises(ValidationFailedError, match="only works for web pages"):
        validate_options(ExtractionMode.JSON_FULL, CASE)
    with pytest.raises(ValidationFailedError):
        validate_options(ExtractionMode.JSON_PATH, CASE)
    # Even if a stored version said so (a hand-edited database): data stays exact.
    content = run(body, JSON_FULL, CASE)
    assert content.comparison_text == content.text == '{\n  "status": "SOLD OUT"\n}'


@pytest.mark.parametrize(
    "mode",
    [ExtractionMode.HTML_FULL_PAGE, ExtractionMode.HTML_CSS_SELECTOR, ExtractionMode.HTML_XPATH],
)
def test_the_option_is_allowed_for_web_pages(mode: ExtractionMode) -> None:
    assert validate_options(mode, CASE) == CASE


def test_options_are_stored_as_a_small_object() -> None:
    assert options_to_json(NO_OPTIONS) == {}
    assert options_to_json(CASE) == {"ignore_case": True}
    assert options_from_json({}) == NO_OPTIONS
    assert options_from_json({"ignore_case": True}) == CASE
    assert options_from_json({"ignore_case": "yes"}) == NO_OPTIONS  # only true counts


async def test_the_worker_applies_the_option_like_direct_extraction() -> None:
    body = b"<main><p>SOLD OUT</p></main>"
    runner = ExtractionRunner(max_chars=500_000, max_matches=100, timeout_seconds=30, max_workers=1)
    for config, rules in ((CSS, ()), (FULL, (IgnoreRule("css", "h1"),)), (FULL, ())):
        content = await runner.run(body, "utf-8", config, rules, CASE)
        assert content == run(body, config, CASE, rules=rules)
        assert content.comparison_text == "sold out"


# --- the text before normalization (preview) ---------------------------------------


def test_raw_text_is_only_kept_when_asked() -> None:
    assert run(html("a")).raw_text is None
    assert run(html("a"), CSS).raw_text is None


@pytest.mark.parametrize(
    ("config", "rules"), [(FULL, ()), (FULL, (IgnoreRule("css", ".x"),)), (CSS, ())]
)
def test_raw_text_is_the_text_before_normalization(
    config: ExtractionConfig, rules: tuple[IgnoreRule, ...]
) -> None:
    body = "<main><p>5\u00a0000\u00a0km</p><p>a\u200bb   c</p></main>".encode()
    content = run(body, config, rules=rules, keep_raw=True)
    assert content.text == "5 000 km\n\nab c"
    assert content.raw_text is not None
    assert "5\u00a0000\u00a0km" in content.raw_text and "a\u200bb   c" in content.raw_text
    assert normalize_text(content.raw_text) == content.text


def test_raw_json_is_the_response_as_received() -> None:
    body = b'{"b": 1,   "a": [2, 1]}'
    content = run(body, JSON_FULL, keep_raw=True)
    assert content.raw_text == '{"b": 1,   "a": [2, 1]}'
    assert content.text == '{\n  "a": [\n    2,\n    1\n  ],\n  "b": 1\n}'


# --- through the API ------------------------------------------------------------------


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.body = html("Running shoes\nStatus: SOLD OUT\nPrice: 89.99 EUR")
    return website


@pytest.fixture
async def app(tmp_path: Path, site: StubWebsite) -> AsyncIterator[FastAPI]:
    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def create(client: AsyncClient, expected: int = 201, **fields: Any) -> dict[str, Any]:
    body = {"name": "Shoes", "url": "https://example.com/shoes", "check_interval_seconds": 3600}
    response = await client.post("/api/monitors", json={**body, **fields})
    assert response.status_code == expected, response.text
    data: dict[str, Any] = response.json()
    return data


async def test_case_only_changes_are_not_changes(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client, ignore_case=True)
    assert (monitor["ignore_case"], monitor["settings_version"]) == (True, 1)
    assert (await check(client, monitor["id"]))["status"] == "baseline"
    saved = await latest_observation(client, monitor["id"])
    assert saved["extracted_text"] == "Running shoes\n\nStatus: SOLD OUT\n\nPrice: 89.99 EUR"
    assert saved["comparison_text"] == "running shoes\n\nstatus: sold out\n\nprice: 89.99 eur"
    assert saved["ignore_case"] is True

    site.body = html("Running Shoes\nStatus: Sold Out\nPrice: 89.99 EUR")
    assert (await check(client, monitor["id"]))["status"] == "unchanged"

    site.body = html("Running Shoes\nStatus: Sold Out\nPrice: 79.99 EUR")
    assert (await check(client, monitor["id"]))["status"] == "changed"
    changes = (await get_json(client, f"/api/monitors/{monitor['id']}/changes"))["items"]
    change = await get_json(client, f"/api/changes/{changes[0]['id']}")
    # The diff is made from the compared (lower-case) text.
    assert "-price: 89.99 eur" in change["diff_text"].splitlines()
    assert "+price: 79.99 eur" in change["diff_text"].splitlines()
    assert change["current_observation"]["ignore_case"] is True


async def test_by_default_case_counts(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client)
    assert monitor["ignore_case"] is False
    await check(client, monitor["id"])
    saved = await latest_observation(client, monitor["id"])
    assert (saved["comparison_text"], saved["ignore_case"]) == (None, False)
    site.body = html("Running shoes\nStatus: Sold out\nPrice: 89.99 EUR")
    assert (await check(client, monitor["id"]))["status"] == "changed"


async def test_switching_the_option_is_a_new_version_and_baseline(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])

    response = await patch(client, monitor["id"], ignore_case=True)
    assert response.status_code == 200, response.text
    edited = response.json()
    assert (edited["ignore_case"], edited["settings_version"]) == (True, 2)
    assert edited["url_revision"] == monitor["url_revision"] + 1
    assert edited["last_status"] == "pending"
    assert (await check(client, monitor["id"]))["status"] == "baseline"

    # Other edits keep the option and the version; sending the same value too.
    edited = (await patch(client, monitor["id"], name="Renamed", ignore_case=True)).json()
    assert (edited["ignore_case"], edited["settings_version"]) == (True, 2)
    assert edited["url_revision"] == monitor["url_revision"] + 1

    edited = (await patch(client, monitor["id"], ignore_case=False)).json()
    assert (edited["ignore_case"], edited["settings_version"]) == (False, 3)
    listed = (await get_json(client, "/api/monitors"))["items"][0]
    assert (listed["ignore_case"], listed["settings_version"]) == (False, 3)


async def test_the_option_keeps_the_rules_and_the_reverse(client: AsyncClient) -> None:
    rule = {"kind": "css", "expression": ".x"}
    monitor = await create(client, ignore_rules=[rule], ignore_case=True)
    edited = (await patch(client, monitor["id"], ignore_case=False)).json()
    assert edited["ignore_rules"] == [rule]
    edited = (await patch(client, monitor["id"], ignore_case=True)).json()
    edited = (await patch(client, monitor["id"], ignore_rules=[])).json()
    assert (edited["ignore_rules"], edited["ignore_case"]) == ([], True)


async def test_json_monitors_refuse_the_option(client: AsyncClient) -> None:
    response = await client.post(
        "/api/monitors",
        json={
            "name": "API",
            "url": "https://example.com/api",
            "check_interval_seconds": 3600,
            "extraction_mode": "json_full",
            "ignore_case": True,
        },
    )
    assert response.status_code == 422
    assert "only works for web pages" in response.json()["detail"]


async def test_a_switch_to_json_needs_the_option_off(client: AsyncClient) -> None:
    monitor = await create(client, ignore_case=True)
    response = await patch(client, monitor["id"], extraction_mode="json_full")
    assert response.status_code == 422
    assert "only works for web pages" in response.json()["detail"]
    assert (await get_json(client, f"/api/monitors/{monitor['id']}"))["settings_version"] == 1

    response = await patch(client, monitor["id"], extraction_mode="json_full", ignore_case=False)
    assert response.status_code == 200, response.text
    assert (response.json()["ignore_case"], response.json()["settings_version"]) == (False, 2)


async def test_null_is_not_a_value_for_the_option(client: AsyncClient) -> None:
    monitor = await create(client)
    response = await patch(client, monitor["id"], ignore_case=None)
    assert response.status_code == 422


async def preview(client: AsyncClient, **fields: Any) -> Any:
    return await client.post(
        "/api/monitors/preview", json={"url": "https://example.com/shoes", **fields}
    )


async def test_the_preview_shows_each_stage(client: AsyncClient, site: StubWebsite) -> None:
    site.body = "<main><p>Status:\u00a0\u00a0SOLD OUT</p><p>Price: 89.99 EUR</p></main>".encode()
    response = await preview(client, ignore_case=True)
    assert response.status_code == 200, response.text
    data = response.json()
    assert "Status:\u00a0\u00a0SOLD OUT" in data["raw_text"]  # before normalization
    assert data["raw_text_length"] == len(data["raw_text"])
    assert data["text"] == "Status: SOLD OUT\n\nPrice: 89.99 EUR"  # after
    assert data["comparison_text"] == "status: sold out\n\nprice: 89.99 eur"  # compared
    assert data["ignore_case"] is True


async def test_the_preview_has_no_raw_text_when_nothing_changed(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.content_type = "application/json"
    site.body = b'{\n  "a": 2\n}'  # already canonical
    data = (await preview(client, extraction_mode="json_full")).json()
    assert (data["raw_text"], data["raw_text_length"]) == (None, len(data["text"]))
    assert (data["comparison_text"], data["ignore_case"]) == (None, False)


async def test_the_json_preview_shows_the_response_as_received(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.content_type = "application/json"
    site.body = b'{"b": 1, "a": 2}'
    data = (await preview(client, extraction_mode="json_full")).json()
    assert data["raw_text"] == '{"b": 1, "a": 2}'
    assert data["text"] == '{\n  "a": 2,\n  "b": 1\n}'


async def test_the_json_preview_refuses_the_option_before_fetching(
    client: AsyncClient, site: StubWebsite
) -> None:
    response = await preview(client, extraction_mode="json_full", ignore_case=True)
    assert response.status_code == 422
    assert site.calls == []
