from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ChangeEvent,
    CheckRun,
    CheckRunStatus,
    ComparisonConfig,
    Monitor,
    Observation,
)
from app.services.comparison_configs import latest_config


async def create(client: AsyncClient, **overrides: Any) -> dict[str, Any]:
    body = {"name": "Docs", "url": "https://example.com/docs", "check_interval_seconds": 3600}
    body.update(overrides)
    response = await client.post("/api/monitors", json=body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


# --- create ---------------------------------------------------------------


async def test_create_monitor_starts_pending_and_due_now(client: AsyncClient) -> None:
    before = datetime.now(UTC)
    monitor = await create(client, url="  HTTPS://Example.com/docs#intro ")

    assert monitor["name"] == "Docs"
    assert monitor["url"] == "https://example.com/docs"  # normalized
    assert monitor["url_revision"] == 1
    assert monitor["is_active"] is True
    assert monitor["last_status"] == "pending"
    assert monitor["last_attempt_at"] is None
    assert monitor["last_success_at"] is None
    assert monitor["last_error"] is None
    next_check = parse(monitor["next_check_at"])
    assert next_check.tzinfo is not None  # timezone-aware UTC in API output
    assert before <= next_check <= datetime.now(UTC)


async def test_created_monitor_is_persisted(client: AsyncClient) -> None:
    created = await create(client)
    response = await client.get(f"/api/monitors/{created['id']}")
    assert response.status_code == 200
    assert response.json() == created


async def test_name_is_trimmed(client: AsyncClient) -> None:
    assert (await create(client, name="  My page  "))["name"] == "My page"


async def test_create_rejects_invalid_url(client: AsyncClient) -> None:
    response = await client.post(
        "/api/monitors",
        json={"name": "x", "url": "ftp://example.com", "check_interval_seconds": 3600},
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": "Only http:// and https:// URLs are supported",
        "code": "validation_error",
    }


async def test_create_rejects_interval_outside_configured_bounds(client: AsyncClient) -> None:
    for interval in (299, 604_801):
        response = await client.post(
            "/api/monitors",
            json={"name": "x", "url": "https://example.com", "check_interval_seconds": interval},
        )
        assert response.status_code == 422
        assert "between 300 and 604800" in response.json()["detail"]


async def test_create_validation_errors_name_fields_without_echoing_input(
    client: AsyncClient,
) -> None:
    response = await client.post(
        "/api/monitors",
        json={"name": "   ", "url": "https://example.com", "check_interval_seconds": "soon-ish"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert {e["field"] for e in body["errors"]} == {"name", "check_interval_seconds"}
    assert "soon-ish" not in response.text


async def test_create_rejects_unknown_fields(client: AsyncClient) -> None:
    response = await client.post(
        "/api/monitors",
        json={
            "name": "x",
            "url": "https://example.com",
            "check_interval_seconds": 3600,
            "headers": {"Authorization": "x"},
        },
    )
    assert response.status_code == 422


async def test_create_rejects_overlong_name(client: AsyncClient) -> None:
    response = await client.post(
        "/api/monitors",
        json={"name": "n" * 201, "url": "https://example.com", "check_interval_seconds": 3600},
    )
    assert response.status_code == 422


# --- list / get -------------------------------------------------------------


async def test_list_is_paginated_newest_first(client: AsyncClient) -> None:
    ids = [(await create(client, name=f"m{i}"))["id"] for i in range(5)]

    page1 = (await client.get("/api/monitors?limit=2&offset=0")).json()
    page2 = (await client.get("/api/monitors?limit=2&offset=2")).json()

    assert page1["total"] == 5
    assert [m["id"] for m in page1["items"]] == ids[::-1][:2]
    assert [m["id"] for m in page2["items"]] == ids[::-1][2:4]
    assert (page1["limit"], page1["offset"]) == (2, 0)


async def test_list_rejects_out_of_range_pagination(client: AsyncClient) -> None:
    assert (await client.get("/api/monitors?limit=0")).status_code == 422
    assert (await client.get("/api/monitors?limit=501")).status_code == 422
    assert (await client.get("/api/monitors?offset=-1")).status_code == 422


async def test_empty_list(client: AsyncClient) -> None:
    assert (await client.get("/api/monitors")).json() == {
        "items": [],
        "total": 0,
        "limit": 100,
        "offset": 0,
    }


async def test_missing_monitor_returns_404(client: AsyncClient) -> None:
    for method, path in [
        ("GET", "/api/monitors/999"),
        ("PATCH", "/api/monitors/999"),
        ("POST", "/api/monitors/999/pause"),
        ("POST", "/api/monitors/999/resume"),
        ("DELETE", "/api/monitors/999"),
    ]:
        response = await client.request(method, path, json={} if method == "PATCH" else None)
        assert response.status_code == 404, (method, path)
        assert response.json() == {"detail": "Monitor not found", "code": "not_found"}


async def test_invalid_monitor_id_is_rejected(client: AsyncClient) -> None:
    assert (await client.get("/api/monitors/0")).status_code == 422
    assert (await client.get("/api/monitors/abc")).status_code == 422


# --- edit -------------------------------------------------------------------


async def test_edit_name_only(client: AsyncClient) -> None:
    created = await create(client)
    response = await client.patch(f"/api/monitors/{created['id']}", json={"name": "Renamed"})
    assert response.status_code == 200
    updated = response.json()
    assert updated["name"] == "Renamed"
    assert updated["url"] == created["url"]
    assert updated["url_revision"] == 1
    assert updated["check_interval_seconds"] == created["check_interval_seconds"]


async def test_edit_interval_reschedules_from_last_attempt(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await create(client)
    # Simulate a check that happened 10 minutes ago.
    monitor = await db_session.get(Monitor, created["id"])
    assert monitor is not None
    last_attempt = datetime.now(UTC) - timedelta(minutes=10)
    monitor.last_attempt_at = last_attempt
    await db_session.commit()

    response = await client.patch(
        f"/api/monitors/{created['id']}", json={"check_interval_seconds": 7200}
    )
    assert response.status_code == 200
    expected = last_attempt + timedelta(seconds=7200)
    assert abs(parse(response.json()["next_check_at"]) - expected) < timedelta(seconds=1)


async def test_edit_interval_never_schedules_in_the_past(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await create(client)
    monitor = await db_session.get(Monitor, created["id"])
    assert monitor is not None
    monitor.last_attempt_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()

    before = datetime.now(UTC)
    response = await client.patch(
        f"/api/monitors/{created['id']}", json={"check_interval_seconds": 300}
    )
    assert parse(response.json()["next_check_at"]) >= before


async def test_edit_rejects_invalid_values(client: AsyncClient) -> None:
    monitor_id = (await create(client))["id"]
    for body in (
        {"check_interval_seconds": 10},
        {"url": "javascript:alert(1)"},
        {"name": ""},
        {"is_active": False},  # must use pause/resume instead
    ):
        response = await client.patch(f"/api/monitors/{monitor_id}", json=body)
        assert response.status_code == 422, body


async def test_edit_url_starts_new_baseline(client: AsyncClient, db_session: AsyncSession) -> None:
    created = await create(client)
    monitor = await db_session.get(Monitor, created["id"])
    assert monitor is not None
    # Simulate an earlier successful check of the old URL.
    monitor.last_status = "unchanged"  # type: ignore[assignment]
    monitor.last_success_at = datetime.now(UTC) - timedelta(hours=1)
    monitor.last_attempt_at = monitor.last_success_at
    await db_session.commit()

    before = datetime.now(UTC)
    response = await client.patch(
        f"/api/monitors/{created['id']}", json={"url": "https://example.org/changelog"}
    )
    updated = response.json()
    assert response.status_code == 200
    assert updated["url"] == "https://example.org/changelog"
    assert updated["url_revision"] == 2
    assert updated["last_status"] == "pending"
    assert updated["last_success_at"] is None
    assert parse(updated["next_check_at"]) >= before


async def test_edit_same_url_does_not_reset_baseline(client: AsyncClient) -> None:
    created = await create(client, url="https://example.com/docs")
    response = await client.patch(
        f"/api/monitors/{created['id']}", json={"url": "HTTPS://EXAMPLE.com/docs#x"}
    )
    assert response.json()["url_revision"] == 1


# --- pause / resume -------------------------------------------------------------


async def test_pause_and_resume(client: AsyncClient) -> None:
    monitor_id = (await create(client))["id"]

    paused = (await client.post(f"/api/monitors/{monitor_id}/pause")).json()
    assert paused["is_active"] is False
    assert paused["next_check_at"] is None

    # Pausing twice is harmless.
    again = await client.post(f"/api/monitors/{monitor_id}/pause")
    assert again.status_code == 200
    assert again.json()["is_active"] is False

    before = datetime.now(UTC)
    resumed = (await client.post(f"/api/monitors/{monitor_id}/resume")).json()
    assert resumed["is_active"] is True
    assert parse(resumed["next_check_at"]) >= before


async def test_editing_paused_monitor_keeps_it_unscheduled(client: AsyncClient) -> None:
    monitor_id = (await create(client))["id"]
    await client.post(f"/api/monitors/{monitor_id}/pause")
    response = await client.patch(
        f"/api/monitors/{monitor_id}",
        json={"check_interval_seconds": 900, "url": "https://example.net/"},
    )
    updated = response.json()
    assert updated["is_active"] is False
    assert updated["next_check_at"] is None
    assert updated["url_revision"] == 2


# --- delete -----------------------------------------------------------------


async def _add_history(session: AsyncSession, monitor_id: int) -> None:
    now = datetime.now(UTC)
    config = await latest_config(session, monitor_id)
    assert config is not None
    first = Observation(
        monitor_id=monitor_id,
        config_id=config.id,
        comparison_format="text-1",
        url_revision=1,
        fetched_at=now,
        requested_url="https://example.com/",
        final_url="https://example.com/",
        http_status_code=200,
        extracted_text="old",
        content_hash="a" * 64,
    )
    second = Observation(
        monitor_id=monitor_id,
        config_id=config.id,
        comparison_format="text-1",
        url_revision=1,
        fetched_at=now,
        requested_url="https://example.com/",
        final_url="https://example.com/",
        http_status_code=200,
        extracted_text="new",
        content_hash="b" * 64,
    )
    session.add_all([first, second])
    await session.flush()
    session.add_all(
        [
            CheckRun(
                monitor_id=monitor_id, status=CheckRunStatus.BASELINE, observation_id=first.id
            ),
            CheckRun(
                monitor_id=monitor_id, status=CheckRunStatus.CHANGED, observation_id=second.id
            ),
            CheckRun(monitor_id=monitor_id, status=CheckRunStatus.FAILED, error_code="timeout"),
            ChangeEvent(
                monitor_id=monitor_id,
                previous_observation_id=first.id,
                current_observation_id=second.id,
                diff_text="-old\n+new\n",
            ),
        ]
    )
    await session.commit()


async def _count(session: AsyncSession, model: type[Any], monitor_id: int) -> int:
    return (
        await session.scalar(
            select(func.count()).select_from(model).where(model.monitor_id == monitor_id)
        )
        or 0
    )


async def test_delete_removes_monitor_and_all_history(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    doomed = (await create(client, name="doomed"))["id"]
    kept = (await create(client, name="kept"))["id"]
    await _add_history(db_session, doomed)
    await _add_history(db_session, kept)

    response = await client.delete(f"/api/monitors/{doomed}")
    assert response.status_code == 204
    assert response.content == b""

    db_session.expire_all()
    assert (await client.get(f"/api/monitors/{doomed}")).status_code == 404
    for model in (ComparisonConfig, CheckRun, Observation, ChangeEvent):
        assert await _count(db_session, model, doomed) == 0, model.__name__
    # The other monitor's history is untouched.
    assert await _count(db_session, ComparisonConfig, kept) == 1
    assert await _count(db_session, CheckRun, kept) == 3
    assert await _count(db_session, Observation, kept) == 2
    assert await _count(db_session, ChangeEvent, kept) == 1


async def test_url_and_interval_edited_together_still_checks_immediately(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    created = await create(client)
    monitor = await db_session.get(Monitor, created["id"])
    assert monitor is not None
    monitor.last_attempt_at = datetime.now(UTC) - timedelta(minutes=10)
    await db_session.commit()

    response = await client.patch(
        f"/api/monitors/{created['id']}",
        json={"url": "https://example.org/", "check_interval_seconds": 7200},
    )
    updated = response.json()
    assert updated["check_interval_seconds"] == 7200
    assert updated["url_revision"] == 2
    # New URL -> baseline check is due now, not "last attempt + interval".
    assert parse(updated["next_check_at"]) <= datetime.now(UTC)


async def test_patch_rejects_explicit_null(client: AsyncClient) -> None:
    monitor_id = (await create(client))["id"]
    for field in ("name", "url", "check_interval_seconds"):
        response = await client.patch(f"/api/monitors/{monitor_id}", json={field: None})
        assert response.status_code == 422, field


async def test_names_with_control_characters_are_rejected(client: AsyncClient) -> None:
    for name in ("a\x00b", "line1\nline2", "tab\there", "bell\x07"):
        response = await client.post(
            "/api/monitors",
            json={"name": name, "url": "https://example.com/", "check_interval_seconds": 3600},
        )
        assert response.status_code == 422, repr(name)
    # Ordinary Unicode is fine.
    assert (await create(client, name="Café – Release notes 🚀"))[
        "name"
    ] == "Café – Release notes 🚀"


async def test_validation_messages_are_clean(client: AsyncClient) -> None:
    response = await client.post(
        "/api/monitors",
        json={"name": "a\nb", "url": "https://example.com/", "check_interval_seconds": 3600},
    )
    message = response.json()["errors"][0]["message"]
    assert message == "Name must not contain control characters such as newlines or tabs"
