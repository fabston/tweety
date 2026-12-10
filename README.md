# tweety
Reverse Engineered Twitter Frontend API.

Fork of [mahrtayyab/tweety](https://github.com/mahrtayyab/tweety), kept working against the current
x.com. Upstream's last release (2.4.1 on PyPI) can no longer authenticate.

What this fork fixes:

- **Logging in with an auth token.** `load_auth_token()` gets its `ct0` cookie from x.com; upstream asks
  business.x.com, which Cloudflare now blocks for scripts.
- **Request signing (`x-client-transaction-id`).** Follows X's current web app builds; upstream's lookup
  fails with "Couldn't get animation key indices".
- **Posting tweets.** `create_tweet` sends the feature flags X now requires.
- **Profile images.** Handles X dropping `profile_image_url_https`.

## Installation
Python 3.10 or newer. Install from this repository, not from PyPI (`tweety-ns` on PyPI is the old upstream release):
```bash
pip install git+https://github.com/fabston/tweety.git
```
Or pin a commit in `requirements.txt`: `tweety-ns @ git+https://github.com/fabston/tweety.git@<commit>`

## Log in with an auth token
Copy the `auth_token` cookie from a browser where you are logged in to x.com, then create the session once:
```python
    from tweety import TwitterAsync
    import asyncio, getpass

    async def main():
        app = TwitterAsync("session")  # writes session.tw_session
        me = await app.load_auth_token(getpass.getpass("auth_token: "))
        print("logged in as", me.username)

    asyncio.run(main())
```
Later runs only need `TwitterAsync("session")` and `await app.connect()`. Create the session on the machine
that will use it: a session file copied to another host is not accepted by X.

The token is a full login to the account: keep it out of code, shell history and git.

## A quick example
```python
    from tweety import TwitterAsync
    import asyncio
    
    async def main():
    
        app = TwitterAsync("session")  # the session created above
        await app.connect()
        all_tweets = await app.get_tweets("elonmusk")
        for tweet in all_tweets:
            print(tweet)

    asyncio.run(main())
```

> [!IMPORTANT] 
> Even Twitter Web Client has a lot of rate limits now, Abusing tweety can lead to `read_only` Twitter account.

Upstream's [documentation](https://mahrtayyab.github.io/tweety_docs/) and [FAQs](https://github.com/mahrtayyab/tweety/wiki/FAQs) still describe the API; only the fixes above differ.

## Tests
```bash
pip install -e ".[dev]"
python run_tests.py --list
```
Tests that need a login read a session file you create yourself (see above); never commit one.
