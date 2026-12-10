import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


async def test_health_reports_api_and_database_ok(client: AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_unknown_route_returns_consistent_404(client: AsyncClient) -> None:
    response = await client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found", "code": "not_found"}


async def test_unhandled_error_returns_generic_500_and_logs_details(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/api/test-crash")
    async def crash() -> None:
        raise RuntimeError("internal detail C:/secret/path.db")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/test-crash")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error", "code": "internal_error"}
    assert "secret" not in response.text
    # Full details are kept in the server log for debugging.
    assert "internal detail" in caplog.text
