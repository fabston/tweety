"""load_auth_token, offline: the ct0 comes from x.com, never from business.x.com (Cloudflare-blocked)."""

import pytest

from tweety.exceptions import DeniedLogin

respx = pytest.importorskip("respx")


@pytest.fixture
def app(tmp_path, monkeypatch):
    from tweety import TwitterAsync

    monkeypatch.chdir(tmp_path)  # the session file lands here
    return TwitterAsync("auth-token-test")


async def test_mints_ct0_from_x_com_and_saves_both_cookies(app, monkeypatch):
    loaded = {}

    async def fake_load_cookies(cookies):
        loaded.update(cookies)
        return "user"

    monkeypatch.setattr(app, "load_cookies", fake_load_cookies)
    with respx.mock(assert_all_called=False) as router:
        home = router.get("https://x.com/", params={"mx": "2"}).respond(
            200, headers={"set-cookie": "ct0=abc123; Path=/"}
        )
        business = router.get(host="business.x.com")
        assert await app.load_auth_token("tok") == "user"

    assert home.called
    assert home.calls.last.request.headers["cookie"] == "auth_token=tok"
    assert not business.called
    assert loaded == {"auth_token": "tok", "ct0": "abc123"}


async def test_a_token_x_com_does_not_accept_is_denied(app):
    with respx.mock(assert_all_called=True) as router:
        router.get("https://x.com/", params={"mx": "2"}).respond(200, text="<html>logged out</html>")
        with pytest.raises(DeniedLogin, match="issued no ct0"):
            await app.load_auth_token("expired")
