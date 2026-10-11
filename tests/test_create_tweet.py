"""Request/response tests for tweet creation — no network, no credentials."""

from types import SimpleNamespace

import pytest


def _builder():
    from tweety.builder import UrlBuilder

    return UrlBuilder()


def _tweet_result(tweet_id="1900000000000000001", text="hello world"):
    return {
        "rest_id": tweet_id,
        "core": {
            "user_results": {
                "result": {
                    "__typename": "User",
                    "rest_id": "42",
                    "core": {"name": "Tester", "screen_name": "tester", "created_at": "Mon Jan 01 00:00:00 +0000 2024"},
                    "legacy": {},
                }
            }
        },
        "legacy": {
            "id_str": tweet_id,
            "full_text": text,
            "created_at": "Mon Jan 01 00:00:00 +0000 2024",
            "entities": {},
            "user_id_str": "42",
        },
    }


@pytest.mark.parametrize(
    "method,url_attr",
    [
        ("create_tweet", "URL_AUSER_CREATE_TWEET"),
        ("create_note_tweet", "URL_AUSER_CREATE_NOTE_TWEET"),
    ],
)
def test_create_tweet_request_matches_web_client(method, url_attr):
    builder = _builder()
    request = getattr(builder, method)("hello", [])
    url = getattr(builder, url_attr)

    assert request["method"] == "POST"
    assert request["url"] == url
    # the body has to carry the same queryId as the URL, not a random one
    assert request["json"]["queryId"] == url.split("/")[-2]
    assert set(request["json"]) == {"variables", "features", "queryId"}
    assert request["json"]["variables"]["tweet_text"] == "hello"
    assert request["json"]["variables"]["media"] == {"media_entities": [], "possibly_sensitive": False}
    assert all(isinstance(value, bool) for value in request["json"]["features"].values())


def test_create_tweet_request_reply_and_quote():
    request = _builder().create_tweet("hi", [], reply_to="123", quote_tweet_url="https://x.com/a/status/9")
    variables = request["json"]["variables"]

    assert variables["reply"] == {"exclude_reply_user_ids": [], "in_reply_to_tweet_id": "123"}
    assert variables["attachment_url"] == "https://x.com/a/status/9"


def test_delete_tweet_request_uses_real_query_id():
    builder = _builder()
    request = builder.delete_tweet("123")

    assert request["json"] == {
        "variables": {"tweet_id": "123"},
        "queryId": builder.URL_AUSER_DELETE_TWEET.split("/")[-2],
    }


def _authorized(app, response):
    async def fake_create_tweet(*args, **kwargs):
        return response

    app.user = SimpleNamespace(id="42")
    app.http.create_tweet = fake_create_tweet
    return app


@pytest.mark.parametrize("key", ["create_tweet", "notetweet_create"])
async def test_create_tweet_parses_both_response_shapes(twitter_async, key):
    response = {"data": {key: {"tweet_results": {"result": _tweet_result()}}}}
    tweet = await _authorized(twitter_async, response).create_tweet("hello world")

    assert str(tweet.id) == "1900000000000000001"
    assert tweet.text == "hello world"


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"data": {"create_tweet": {"tweet_results": {}}}}, "did not create"),
        (
            {
                "data": {"create_tweet": {"tweet_results": {}}},
                "errors": [{"code": 226, "message": "This request looks like it might be automated."}],
            },
            "[226]",
        ),
    ],
)
async def test_create_tweet_raises_when_twitter_refuses(twitter_async, response, expected):
    from tweety.exceptions import TwitterError

    with pytest.raises(TwitterError) as raised:
        await _authorized(twitter_async, response).create_tweet("hello world")

    assert expected in str(raised.value)
