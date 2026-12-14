import pytest

from app.config import get_settings
from app.main import _API_RATE_LIMITER
from app.services.auth_service import AuthService


@pytest.fixture(autouse=True)
def _legacy_test_auth_compat(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """
    Preserve Phase 1-8.3 test compatibility without altering existing test assertions.
    Phase 9 test suites (test_phase9_*.py) run with strict backend auth_required=True.
    """
    module_name = request.module.__name__.rsplit(".", 1)[-1]
    if not module_name.startswith("test_phase9"):
        monkeypatch.setenv("AUTH_REQUIRED", "false")
        monkeypatch.setenv("ALLOW_PRIVATE_MEDIA_URLS", "true")
    _API_RATE_LIMITER.reset()
    AuthService.reset_rate_limiter()
    get_settings.cache_clear()
    yield
    _API_RATE_LIMITER.reset()
    AuthService.reset_rate_limiter()
    get_settings.cache_clear()
