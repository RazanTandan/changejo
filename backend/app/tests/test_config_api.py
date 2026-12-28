from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.tests.conftest import make_settings


async def test_config_exposes_only_public_settings(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        min_check_interval_seconds=600,
        telegram_bot_token="123456789:AAsecretTokenForTestsOnly_abcdefghij",
        telegram_chat_id="42",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/config")
    assert response.status_code == 200
    assert response.json() == {
        "min_check_interval_seconds": 600,
        "max_check_interval_seconds": 604_800,
        "scheduler_enabled": False,
        "scheduler_poll_interval_seconds": 30,
        "extraction_modes": [
            "html_full_page",
            "html_css_selector",
            "html_xpath",
            "json_full",
            "json_path",
        ],
        "extraction_timeout_seconds": 10.0,
        "extraction_max_matches": 1000,
        "max_retries": 2,
        "fetch_host_spacing_seconds": 2.0,
    }
    assert "secret" not in response.text and str(tmp_path) not in response.text
