"""V3 structural JSON diff: paths, arrays, values, bounds; and how changes store it."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.migrate import run_migrations
from app.db.models import ChangeEvent, CheckRun, CheckRunStatus, DiffFormat
from app.db.session import create_engine
from app.main import create_app
from app.services import json_diff
from app.services.comparison import JSON_FORMAT, TEXT_FORMAT
from app.services.json_content import canonical_json
from app.services.json_diff import JsonChange, JsonDiff, json_structural_diff
from app.services.notifications import ChangeNotice, format_change_message
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, get_json
from app.tests.test_extraction_settings import make_v1_database


def diff(old: Any, new: Any) -> JsonDiff:
    result = json_structural_diff(canonical_json(old), canonical_json(new), as_list=False)
    assert result is not None
    return result


def listed(old: Any, new: Any) -> list[tuple[str, str, str | None, str | None]]:
    return [(c.op, c.path, c.old, c.new) for c in diff(old, new).changes]


# --- objects and values ----------------------------------------------------------------


def test_the_example_from_the_roadmap() -> None:
    old = {"version": "2.4.0", "deprecated_endpoint": "/v1", "features": {"search": True}}
    new = {"version": "2.5.0", "features": {"search": True, "new_dashboard": True}}
    assert listed(old, new) == [
        ("removed", "$.deprecated_endpoint", '"/v1"', None),
        ("added", "$.features.new_dashboard", None, "true"),
        ("changed", "$.version", '"2.4.0"', '"2.5.0"'),
    ]
    result = diff(old, new)
    assert (result.changed, result.added, result.removed) == (1, 1, 1)
    assert (result.truncated, result.approximate) == (False, False)


def test_nothing_changed_gives_no_entries() -> None:
    value = {"a": [1, {"b": None}], "c": "x"}
    result = diff(value, value)
    assert result.changes == () and (result.changed, result.added, result.removed) == (0, 0, 0)


def test_nested_objects_are_compared_inside() -> None:
    old = {"a": {"b": {"c": 1, "d": [1, 2]}}}
    new = {"a": {"b": {"c": 2, "d": [1, 2]}}}
    assert listed(old, new) == [("changed", "$.a.b.c", "1", "2")]


@pytest.mark.parametrize(
    ("old", "new"),
    [(1, 1.0), (1, "1"), (1, True), (0, False), (None, False), ("", None), ([], {}), ({}, None)],
)
def test_values_of_another_type_are_changes(old: Any, new: Any) -> None:
    assert listed({"x": old}, {"x": new}) == [
        ("changed", "$.x", canonical_json(old), canonical_json(new))
    ]


def test_a_value_that_becomes_null_is_not_removed() -> None:
    assert listed({"x": 1}, {"x": None}) == [("changed", "$.x", "1", "null")]
    assert listed({"x": None}, {}) == [("removed", "$.x", "null", None)]


def test_big_integers_are_exact() -> None:
    old, new = {"id": 12345678901234567890}, {"id": 12345678901234567891}
    assert listed(old, new) == [("changed", "$.id", "12345678901234567890", "12345678901234567891")]


def test_an_added_object_is_one_entry() -> None:
    assert listed({}, {"new": {"a": 1, "b": [1, 2]}}) == [
        ("added", "$.new", None, canonical_json({"a": 1, "b": [1, 2]}))
    ]


@pytest.mark.parametrize(
    ("key", "path"),
    [
        ("plain_name1", "$.plain_name1"),
        ("_x", "$._x"),
        ("1st", "$['1st']"),
        ("odd key", "$['odd key']"),
        ("dash-ed", "$['dash-ed']"),
        ("it's", "$['it\\'s']"),
        ("back\\slash", "$['back\\\\slash']"),
        ("line\nbreak\ttab", "$['line\\nbreak\\ttab']"),
        ("bell\x07", "$['bell\\u0007']"),
        ("größe", "$['größe']"),
        ("", "$['']"),
    ],
)
def test_paths_are_stable_and_escaped(key: str, path: str) -> None:
    assert listed({}, {key: 1}) == [("added", path, None, "1")]


def test_changes_come_in_document_order() -> None:
    old = {"b": 1, "a": [1, 2], "c": {"z": 1, "y": 1}}
    new = {"b": 2, "a": [1, 3], "c": {"z": 2, "y": 2}}
    assert [c.path for c in diff(old, new).changes] == ["$.a[1]", "$.b", "$.c.y", "$.c.z"]
    assert diff(old, new) == diff(old, new)  # deterministic


# --- arrays ---------------------------------------------------------------------------


def test_inserting_an_element_is_one_addition() -> None:
    old = {"items": ["b", "c", "d", "e"]}
    new = {"items": ["a", "b", "c", "d", "e"]}
    assert listed(old, new) == [("added", "$.items[0]", None, '"a"')]


def test_removing_an_element_uses_its_old_position() -> None:
    old = [{"id": 1}, {"id": 2}, {"id": 3}]
    new = [{"id": 1}, {"id": 3}]
    assert listed(old, new) == [("removed", "$[1]", canonical_json({"id": 2}), None)]


def test_a_changed_element_is_compared_inside() -> None:
    old = [{"name": "a", "price": 10}, {"name": "b", "price": 20}, {"name": "c", "price": 30}]
    new = [{"name": "a", "price": 10}, {"name": "b", "price": 25}, {"name": "c", "price": 30}]
    assert listed(old, new) == [("changed", "$[1].price", "20", "25")]


def test_replaced_runs_of_another_length_are_removed_and_added() -> None:
    assert listed([1, 2, 3, 9], [1, 7, 9, 10]) == [
        ("removed", "$[1]", "2", None),
        ("removed", "$[2]", "3", None),
        ("added", "$[1]", None, "7"),
        ("added", "$[3]", None, "10"),
    ]


def test_replaced_runs_of_the_same_length_are_compared_element_by_element() -> None:
    assert listed([1, 2, 3, 9], [1, 7, 8, 9]) == [
        ("changed", "$[1]", "2", "7"),
        ("changed", "$[2]", "3", "8"),
    ]


def test_array_order_counts() -> None:
    # No sorting and no IDs assumed: a reorder is a change.
    result = diff([1, 2, 3], [3, 2, 1])
    assert result.changes
    assert result.changed + result.added + result.removed >= 2


def test_arrays_inside_arrays() -> None:
    assert listed([[1, 2], [3, 4]], [[1, 2], [3, 5]]) == [("changed", "$[1][1]", "4", "5")]


def test_an_element_whose_type_changes() -> None:
    assert listed([1, [2]], [1, {"a": 2}]) == [
        ("changed", "$[1]", canonical_json([2]), canonical_json({"a": 2}))
    ]


def test_positions_when_the_versions_number_items_differently() -> None:
    # Removed items keep the previous version's positions; added and changed
    # items get the current version's, also where the two differ.
    old = [{"v": "a"}, {"v": "b"}, {"v": "x"}, {"v": "y"}, {"v": "c"}, {"v": 1}]
    new = [{"v": "new"}, {"v": "a"}, {"v": "b"}, {"v": "c"}, {"v": 2}]
    assert listed(old, new) == [
        ("added", "$[0]", None, canonical_json({"v": "new"})),
        ("removed", "$[2]", canonical_json({"v": "x"}), None),
        ("removed", "$[3]", canonical_json({"v": "y"}), None),
        ("changed", "$[4].v", "1", "2"),
    ]


def test_array_items_match_only_when_equal_as_json() -> None:
    # "1" and 1 print alike in Python but are different JSON values.
    assert listed(["1", 2], [1, 2, 3]) == [
        ("changed", "$[0]", '"1"', "1"),
        ("added", "$[2]", None, "3"),
    ]
    assert listed([True, 2], [1, 2]) == [("changed", "$[0]", "true", "1")]


def test_very_long_arrays_are_not_matched_element_by_element() -> None:
    old = list(range(12_000))
    new = [-1, *range(1, 12_000), 5]  # first changed, one added at the end
    result = diff(old, new)
    assert result.approximate
    # Still a correct description of the change, just less precise.
    assert result.added + result.removed + result.changed > 0


def test_long_arrays_within_the_limit_are_matched() -> None:
    old = list(range(3_000))
    new = [*range(1_500), -1, *range(1_500, 3_000)]
    result = diff(old, new)
    assert not result.approximate
    assert [(c.op, c.path) for c in result.changes] == [("added", "$[1500]")]


# --- JSONPath monitors: the selected values as a list ---------------------------------


def test_jsonpath_results_are_compared_as_a_list() -> None:
    old = "\n\n".join(canonical_json(v) for v in ["2.4.0", {"a": 1}])
    new = "\n\n".join(canonical_json(v) for v in ["2.5.0", {"a": 1}, True])
    result = json_structural_diff(old, new, as_list=True)
    assert result is not None
    assert [(c.op, c.path, c.old, c.new) for c in result.changes] == [
        ("changed", "$[0]", '"2.4.0"', '"2.5.0"'),
        ("added", "$[2]", None, "true"),
    ]


def test_canonical_json_never_contains_a_blank_line() -> None:
    value = {"s": "a\n\nb", "e": [], "o": {}, "n": [[], {}]}
    assert "\n\n" not in canonical_json(value)


# --- bounds ---------------------------------------------------------------------------


def test_at_most_200_changes_are_kept_but_all_are_counted() -> None:
    old = {f"k{i:04}": i for i in range(500)}
    new = {f"k{i:04}": i + 1 for i in range(500)}
    result = diff(old, new)
    assert len(result.changes) == json_diff.MAX_CHANGES == 200
    assert (result.changed, result.truncated) == (500, True)
    assert result.changes[0].path == "$.k0000" and result.changes[-1].path == "$.k0199"


def test_long_values_and_paths_are_cut() -> None:
    long_key = "k" * 1000
    result = diff({long_key: "a" * 5000}, {long_key: "b" * 5000})
    (change,) = result.changes
    assert change.old is not None and change.new is not None
    assert len(change.old) == len(change.new) == json_diff.MAX_VALUE_CHARS
    assert change.old.endswith("…") and change.new.startswith('"bbb')
    assert len(change.path) == json_diff.MAX_PATH_CHARS and change.path.endswith("…")


def test_the_stored_form() -> None:
    result = diff({f"k{i:04}": i for i in range(300)}, {f"k{i:04}": i + 1 for i in range(300)})
    payload = json_diff.json_diff_payload(result)
    assert payload["truncated"] is True
    assert payload["approximate"] is False
    assert len(payload["changes"]) == json_diff.MAX_CHANGES
    assert payload["changes"][0] == {"op": "changed", "path": "$.k0000", "old": "0", "new": "1"}
    small = json_diff.json_diff_payload(diff({"a": 1}, {"b": 1}))
    assert small == {
        "changes": [
            {"op": "removed", "path": "$.a", "old": "1", "new": None},
            {"op": "added", "path": "$.b", "old": None, "new": "1"},
        ],
        "truncated": False,
        "approximate": False,
    }
    rough = diff(list(range(12_000)), [-1, *range(1, 12_000), 5])
    assert json_diff.json_diff_payload(rough)["approximate"] is True


def test_page_text_never_gets_a_structural_diff() -> None:
    # Page text that happens to be valid JSON is still page text.
    page = json_diff.change_diff("1", "2", comparison_format=TEXT_FORMAT, as_list=False)
    assert page.json is None
    assert page.text.added_lines == 1
    data = json_diff.change_diff("1", "2", comparison_format=JSON_FORMAT, as_list=False)
    assert data.json is not None
    assert data.json.changed == 1


def test_a_cut_text_gives_no_structural_diff() -> None:
    whole = canonical_json({"a": list(range(100))})
    assert json_structural_diff(whole[:50], whole, as_list=False) is None
    assert json_structural_diff(whole, whole[:-3], as_list=True) is None


def test_deep_documents_work() -> None:
    old: Any = 1
    new: Any = 2
    for _ in range(60):
        old, new = {"a": old}, {"a": new}
    (change,) = diff(old, new).changes
    assert change.path == "$" + ".a" * 60


# --- stored with change events --------------------------------------------------------


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.content_type = "application/json"
    website.body = json.dumps({"version": "2.4.0", "items": [{"n": 1}, {"n": 2}]}).encode()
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


async def create(client: AsyncClient, **fields: Any) -> dict[str, Any]:
    body = {
        "name": "API",
        "url": "https://example.com/api",
        "check_interval_seconds": 3600,
        "extraction_mode": "json_full",
        **fields,
    }
    response = await client.post("/api/monitors", json=body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def latest_change(client: AsyncClient, monitor_id: int) -> dict[str, Any]:
    items = (await get_json(client, f"/api/monitors/{monitor_id}/changes"))["items"]
    data: dict[str, Any] = await get_json(client, f"/api/changes/{items[0]['id']}")
    assert {k: data[k] for k in ("paths_added", "paths_removed", "paths_changed")} == {
        k: items[0][k] for k in ("paths_added", "paths_removed", "paths_changed")
    }
    return data


async def test_a_json_change_stores_the_structural_diff(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.body = json.dumps({"version": "2.5.0", "items": [{"n": 1}, {"n": 3}, {"n": 2}]}).encode()
    assert (await check(client, monitor["id"]))["status"] == "changed"
    change = await latest_change(client, monitor["id"])
    assert change["diff_format"] == "json-1"
    assert (change["paths_changed"], change["paths_added"], change["paths_removed"]) == (1, 1, 0)
    assert change["json_diff"] == {
        "changes": [
            {"op": "added", "path": "$.items[1]", "old": None, "new": '{\n  "n": 3\n}'},
            {"op": "changed", "path": "$.version", "old": '"2.4.0"', "new": '"2.5.0"'},
        ],
        "truncated": False,
        "approximate": False,
    }
    assert "+" in change["diff_text"]  # the line diff is still there


async def test_jsonpath_changes_use_positions_in_the_results(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(
        client, extraction_mode="json_path", extraction_expression="$.items[*].n"
    )
    await check(client, monitor["id"])
    site.body = json.dumps({"version": "2.4.0", "items": [{"n": 1}, {"n": 5}]}).encode()
    await check(client, monitor["id"])
    change = await latest_change(client, monitor["id"])
    assert change["json_diff"]["changes"] == [
        {"op": "changed", "path": "$[1]", "old": "2", "new": "5"}
    ]


async def test_ignored_values_never_appear_in_the_structural_diff(
    client: AsyncClient, site: StubWebsite
) -> None:
    rules = [{"kind": "jsonpath", "expression": "$.version"}]
    monitor = await create(client, ignore_rules=rules)
    await check(client, monitor["id"])
    site.body = json.dumps({"version": "9.9.9", "items": [{"n": 1}]}).encode()
    await check(client, monitor["id"])
    change = await latest_change(client, monitor["id"])
    assert [c["path"] for c in change["json_diff"]["changes"]] == ["$.items[1]"]
    assert change["paths_removed"] == 1


async def test_a_cut_json_text_keeps_only_the_line_diff(tmp_path: Path, site: StubWebsite) -> None:
    application = create_app(make_settings(tmp_path, max_extracted_text_chars=1000), fetcher=site)
    site.body = json.dumps({"a": list(range(400))}).encode()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            monitor = await create(client)
            await check(client, monitor["id"])
            site.body = json.dumps({"a": [-1, *range(1, 400)]}).encode()
            assert (await check(client, monitor["id"]))["status"] == "changed"
            change = await latest_change(client, monitor["id"])
    assert change["diff_format"] == "unified-1"
    assert change["json_diff"] is None
    assert (change["paths_added"], change["paths_removed"], change["paths_changed"]) == (
        None,
        None,
        None,
    )


async def test_page_changes_have_only_the_line_diff(tmp_path: Path) -> None:
    site = StubWebsite()
    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/monitors",
                json={"name": "P", "url": "https://example.com/", "check_interval_seconds": 3600},
            )
            monitor = response.json()
            await check(client, monitor["id"])
            site.body = b"<p>Something else</p>"
            assert (await check(client, monitor["id"]))["status"] == "changed"
            change = await latest_change(client, monitor["id"])
    assert (change["diff_format"], change["json_diff"], change["paths_added"]) == (
        "unified-1",
        None,
        None,
    )


async def test_v1_changes_keep_their_line_diff_after_the_upgrade(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    await make_v1_database(path, ("<p>Version 1</p>", "<p>Version 2</p>"))
    engine = create_engine(path)
    await run_migrations(engine)
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT diff_format, json_diff, paths_added, paths_removed, paths_changed,"
                    " diff_text FROM change_events"
                )
            )
        ).one()
    await engine.dispose()
    assert tuple(row) == ("unified-1", None, None, None, None, "--- previous")


# --- notifications and database rules ---------------------------------------------------


class RecordingNotifier:
    def __init__(self) -> None:
        self.notices: list[ChangeNotice] = []

    async def send_change(self, notice: ChangeNotice) -> None:
        self.notices.append(notice)


async def test_a_json_change_is_notified_with_its_value_counts(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.body = json.dumps({"version": "2.5.0", "items": [{"n": 1}, {"n": 3}, {"n": 2}]}).encode()
    assert (await check(client, monitor["id"]))["status"] == "changed"
    async with app.state.sessionmaker() as session:
        run = await session.scalar(
            select(CheckRun).where(CheckRun.status == CheckRunStatus.CHANGED)
        )
    assert run is not None
    notifier = RecordingNotifier()
    await app.state.check_runner._notify_change(notifier, run)
    [notice] = notifier.notices
    assert notice.json_paths == (1, 1, 0)  # changed, added, removed


def test_the_notification_names_the_value_counts_for_json() -> None:
    from datetime import UTC, datetime

    notice = ChangeNotice(1, "API", "https://e.com/", datetime(2026, 12, 28, tzinfo=UTC), 4, 2)
    assert "Values:" not in format_change_message(notice, None)
    notice = ChangeNotice(
        1, "API", "https://e.com/", datetime(2026, 12, 28, tzinfo=UTC), 4, 2, json_paths=(2, 1, 0)
    )
    assert format_change_message(notice, None).endswith(
        "Lines: +4 added, -2 removed\nValues: 2 changed, 1 added, 0 removed"
    )


async def _event(db_session: AsyncSession, **fields: Any) -> None:
    from app.tests.test_database import _config, _monitor, _observation

    monitor = _monitor()
    db_session.add(monitor)
    await db_session.flush()
    config = _config(monitor.id)
    db_session.add(config)
    await db_session.flush()
    a, b = _observation(monitor.id, config.id, "a"), _observation(monitor.id, config.id, "b")
    db_session.add_all([a, b])
    await db_session.flush()
    db_session.add(
        ChangeEvent(
            monitor_id=monitor.id,
            previous_observation_id=a.id,
            current_observation_id=b.id,
            diff_text="",
            **fields,
        )
    )
    await db_session.flush()


JSON_FIELDS = {
    "diff_format": DiffFormat.JSON_1,
    "json_diff": {"changes": [], "truncated": False, "approximate": False},
    "paths_added": 0,
    "paths_removed": 0,
    "paths_changed": 0,
}


async def test_the_database_accepts_both_formats(db_session: AsyncSession) -> None:
    await _event(db_session)
    await _event(db_session, **JSON_FIELDS)


@pytest.mark.parametrize(
    "fields",
    [
        {"diff_format": "json-2"},
        {**JSON_FIELDS, "json_diff": None},
        {**JSON_FIELDS, "paths_changed": None},
        {"diff_format": DiffFormat.UNIFIED_1, "paths_added": 1},
        {"diff_format": DiffFormat.UNIFIED_1, "json_diff": {"changes": []}},
        {**JSON_FIELDS, "json_diff": [1, 2]},
    ],
)
async def test_the_database_refuses_inconsistent_diffs(
    db_session: AsyncSession, fields: dict[str, Any]
) -> None:
    with pytest.raises(IntegrityError):
        await _event(db_session, **fields)


def test_json_change_is_a_plain_record() -> None:
    assert JsonChange("added", "$.a", None, "1").new == "1"
