"""How long Nominatim is skipped after each kind of failure."""
import httpx
import pytest

from services import geocoding

POLICY_DENIAL = "Access denied. See https://operations.osmfoundation.org/policies/nominatim/"


def _status_error(status: int, body: str = "") -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://nominatim.invalid/reverse")
    response = httpx.Response(status, request=request, text=body)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def test_operator_policy_denial_is_not_retried_during_the_session():
    """The operator denying this application does not clear within minutes."""
    cooldown = geocoding._nominatim_cooldown_for_error(_status_error(403, POLICY_DENIAL))

    assert cooldown == geocoding._NOMINATIM_POLICY_COOLDOWN
    assert cooldown >= 12 * 60 * 60


@pytest.mark.parametrize("body", ["", "<html>Blocked by proxy</html>"])
def test_other_forbidden_responses_are_retried_after_fifteen_minutes(body):
    """A proxy or VPN exit can answer 403 too; that may clear on its own."""
    assert geocoding._nominatim_cooldown_for_error(_status_error(403, body)) == 15 * 60


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_failures_are_retried_after_a_minute(status):
    assert geocoding._nominatim_cooldown_for_error(_status_error(status)) == 60


def test_network_errors_are_retried_after_a_minute():
    assert geocoding._nominatim_cooldown_for_error(httpx.ConnectError("offline")) == 60


def test_other_client_errors_do_not_suspend_the_provider():
    assert geocoding._nominatim_cooldown_for_error(_status_error(400)) == 0


async def test_policy_denial_stops_further_nominatim_requests(monkeypatch):
    requested = []

    class DenyingClient:
        async def get(self, url, **kwargs):
            requested.append(url)
            return httpx.Response(403, request=httpx.Request("GET", url), text=POLICY_DENIAL)

    monkeypatch.setattr(geocoding, "_get_client", DenyingClient)
    monkeypatch.setattr(geocoding, "_nominatim_cooldown_until", 0.0)
    monkeypatch.setattr(geocoding, "_nominatim_last_request_at", 0.0)
    service = geocoding.GeocodingService()
    fallbacks = []

    async def photon(lat, lng):
        fallbacks.append((lat, lng))

    monkeypatch.setattr(service, "_reverse_photon", photon)

    await service._reverse_uncached(1.0, 2.0)
    await service._reverse_uncached(3.0, 4.0)

    assert len(requested) == 1
    assert fallbacks == [(1.0, 2.0), (3.0, 4.0)]
