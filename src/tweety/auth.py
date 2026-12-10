import getpass
from http.cookiejar import MozillaCookieJar
from typing import Optional, Union

from . import constants
from .builder import FlowData
from .exceptions import ActionRequired, ArkoseLoginRequired, DeniedLogin, InvalidCredentials
from .types.n_types import Cookies
from .utils import find_objects


class AuthMethods:
    async def connect(self) -> Optional["User"]:  # noqa: F821
        """
        This method will be used to connect to already saved session in disk
        """

        if not self.session.logged_in:
            return

        self.request.cookies = self.session.cookies_dict()
        self.user = await self.request.verify_cookies()
        await self.session.save_session(self.cookies, self.user)
        self.is_user_authorized = True
        return self.user

    async def start(
        self,
        username: str | None = None,
        password: str | None = None,
        *,
        extra: str | None = None,
    ) -> Optional["User"]:  # noqa: F821
        """
        Interactive Version of `sign_in` which will ask user for inputs
        Most of the time , this would be the only method you will be working with,
        it will check for existing sessions and login to it if available

        :param username: (`str`) Username of the user
        :param password: (`str`) Password of the user
        :param extra: (`str`) If you have 2-Factor authentication enabled and already have a code ,
                                or any other action required for completing the login process
                                it will be passed to this parameter
        :return: .types.twDataTypes.User (the user which is authenticated)
        """

        username = input("Please enter the Username: ") if not username else username
        password = getpass.getpass("Please enter your password: ") if not password else password

        _extra = extra
        _extra_once = False
        while not self.logged_in:
            try:
                return await self.sign_in(username, password, extra=_extra)
            except ActionRequired as e:
                _extra = input(f"\rAction Required :> {str(e.message)} : ")
                _extra_once = True
            except InvalidCredentials as ask_info:
                if _extra_once:
                    _extra = input(f"\rAction Required :> {str(ask_info.message)} : ")
                else:
                    raise ask_info

    async def sign_in(
        self,
        username: str,
        password: str,
        *,
        extra: str | None = None,
    ) -> Optional["User"]:  # noqa: F821
        """
        - This method can be used to sign in to Twitter using username and password
        - It will also check for the saved session for the username in the disk

        :param username: (`str`) Username of the user
        :param password: (`str`) Password of the user
        :param extra: (`str`) If you have 2-Factor authentication enabled and already have a code ,
                                or any other action required for completing the login process
                                it will be passed to this parameter
        :return: .types.twDataTypes.User (the user which is authenticated)
        """

        if self.session.logged_in and self.session.user["username"].lower() == username.lower():
            try:
                return await self.connect()
            except InvalidCredentials:
                self.request.cookies = None
                pass

        self._username = username
        self._password = password
        self._extra = extra
        self._captcha_token = None

        if not self._login_flow:
            self._login_flow = FlowData()

        if not self._login_flow_state:
            self._login_flow_state = self._login_flow.initial_state

        return await self._login()

    async def load_cookies(
        self,
        cookies: Union[str, dict, MozillaCookieJar],
    ) -> Optional["User"]:  # noqa: F821
        """
        This method can be used to load the already authenticated cookies from Twitter

        :param cookies:  (`str`, `dict`, `MozillaCookieJar`) The Cookies to load
        :return: .types.twDataTypes.User (the user which is authenticated)
        """
        self.cookies = Cookies(cookies)
        await self.session.save_session(self.cookies, None)
        return await self.connect()

    async def load_auth_token(self, auth_token: str) -> Optional["User"]:  # noqa: F821
        """
        Log in with only the ``auth_token`` cookie of a logged-in browser: the ``ct0`` CSRF cookie
        is minted here, and the session file is written as with :meth:`load_cookies`.

        Mint the session on the machine that will use it: X ties ``ct0`` to the client that asked
        for it, and a session copied to another host gets the logged-out page.

        :param auth_token: (`str`) The ``auth_token`` cookie value
        :return: .types.twDataTypes.User (the user which is authenticated)
        """
        temp_cookie = {"auth_token": auth_token}
        # x.com answers a valid auth_token with a ct0 cookie. The old source, business.x.com, now sits
        # behind a Cloudflare challenge that every HTTP client fails.
        res = await self.request.session.get(
            "https://x.com/?mx=2",
            cookies=temp_cookie,
            headers={"User-Agent": constants.REQUEST_USER_AGENT},
        )
        if not res.cookies.get("ct0"):
            # No `response=`: TwitterError would replace this message with the page's whole HTML.
            raise DeniedLogin(
                message=f"Auth Token isn't Valid: x.com issued no ct0 for it (HTTP {res.status_code}; expired, logged out or mistyped)",
            )

        temp_cookie.update(dict(res.cookies))
        return await self.load_cookies(temp_cookie)

    @staticmethod
    def _get_action_text(response) -> str:
        primary_message = find_objects(response, "primary_text", None, none_value={})
        secondary_message = find_objects(response, "secondary_text", None, none_value={})
        if primary_message:
            if isinstance(primary_message, list):
                primary_message = primary_message[0]

            primary_message = primary_message.get("text", "")

        if secondary_message:
            if isinstance(secondary_message, list):
                secondary_message = secondary_message[0]
            secondary_message = secondary_message.get("text", "")
        return f"{primary_message}. {secondary_message}"

    async def _login(self):

        while not self.logged_in:
            _login_payload = self._login_flow.get(
                self._login_flow_state,
                json_=self._last_json,
                username=self._username,
                password=self._password,
                extra=self._extra,
                captcha_token=self._captcha_token,
            )

            # Twitter now often asks for multiple verifications
            if self._login_flow_state in constants.AUTH_ACTION_REQUIRED_KEYS:
                self._extra = None

            response = await self.request.login(self._login_url, _payload=_login_payload)

            self._last_json = response.json()

            if response.cookies.get("att"):
                self.request.headers = {"att": response.cookies.get("att")}

            if self._last_json.get("status") != "success":
                raise DeniedLogin(response=response, message=response.text)

            subtask = self._last_json["subtasks"][0].get("subtask_id")
            self._login_url = self._login_url.split("?")[0]
            self._login_flow_state = subtask

            if subtask in constants.AUTH_ACTION_REQUIRED_KEYS and not self._extra:
                message = self._get_action_text(self._last_json)
                raise ActionRequired(0, "ActionRequired", response, message)

            if subtask == "ArkoseLogin":
                # if self._captcha_solver is None:
                raise ArkoseLoginRequired(response=response)

                # token = await self.request.solve_captcha(websiteUrl="https://iframe.arkoselabs.com")
                # token = self.request.solve_captcha(websiteUrl="https://twitter.com/i/flow/login", blob_data=data[0])
                # self._captcha_token = token

            if subtask == "DenyLoginSubtask":
                reason = self._get_action_text(self._last_json)
                raise DeniedLogin(response=response, message=reason)

            if subtask == "LoginSuccessSubtask":
                self.request.remove_header("att")
                self.cookies = Cookies(dict(response.cookies))
                await self.session.save_session(self.cookies, None)
                return await self.connect()

        raise DeniedLogin(response=response, message="Unknown Error Occurred")
