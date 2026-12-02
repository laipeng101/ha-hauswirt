"""Authenticated HTTPS client for the Hauswirt account and device APIs."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from .device import (
    Device,
    JsonObject,
    Profile,
    Request,
    as_id,
    as_int,
    as_object,
    as_text,
)

BASE_URL = "https://shanghongbei.com/app"
REQUEST_TIMEOUT = 12
TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)


class CloudError(Exception):
    """A Hauswirt API failure."""


class CloudUnavailable(CloudError):
    """No usable response arrived from the vendor."""


class InvalidResponse(CloudError):
    """The vendor response does not match the App contract."""


class AuthenticationExpired(CloudError):
    """The API rejected the current session."""


class RateLimited(CloudUnavailable):
    """The vendor is rate limiting requests."""


class Rejected(CloudError):
    """The vendor explicitly rejected the request."""


@dataclass(frozen=True, slots=True)
class Account:
    """The credentials of one account session."""

    id: str
    token: str = field(repr=False)


class CloudClient:
    """Call the same HTTPS endpoints as the device pages."""

    def __init__(self, session: aiohttp.ClientSession, account: Account | None = None):
        self._session = session
        self._account = account

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: JsonObject | None = None,
    ) -> Any:
        headers = {"Authorization": self._account.token} if self._account else None
        try:
            async with self._session.request(
                method,
                BASE_URL + path,
                params=params,
                json=body,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=False,
            ) as response:
                status = response.status
                if status == 401:
                    raise AuthenticationExpired
                if status == 429:
                    raise RateLimited
                if status >= 500:
                    raise CloudUnavailable
                if not 200 <= status < 300:
                    raise Rejected
                result = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CloudUnavailable from err
        except ValueError as err:
            raise InvalidResponse from err

        if not isinstance(result, dict):
            raise InvalidResponse
        code = as_int(result.get("code"))
        if code == 401:
            raise AuthenticationExpired
        if code == 429:
            raise RateLimited
        if code is None:
            raise InvalidResponse
        if code != 200:
            raise Rejected
        return result.get("data")

    async def async_send_code(self, phone: str) -> None:
        """Request one login code for the specified mainland China number."""
        await self._request("POST", "/sys/sendSmsCode", body={"phone": phone})

    async def async_login(self, phone: str, code: str) -> Account:
        """Exchange the user's SMS code for a session."""
        data = as_object(
            await self._request(
                "POST", "/sys/loginBySmsCode", body={"phone": phone, "code": code}
            )
        )
        account_id = as_id(as_object(data.get("user")).get("id"))
        token = as_text(data.get("token"))
        if not account_id or not token or any(c in token for c in ("\r", "\n")):
            raise InvalidResponse
        return Account(account_id, token)

    async def async_devices(
        self, profiles: Mapping[int, Profile]
    ) -> tuple[Device, ...]:
        """List the supported devices paired with this account in the app."""
        if self._account is None:
            raise AuthenticationExpired
        data = await self._request(
            "GET", "/device/", params={"userId": self._account.id}
        )
        if not isinstance(data, list):
            raise InvalidResponse
        devices: dict[str, Device] = {}
        for item in data:
            record = as_object(item)
            product_id = as_int(record.get("productId"))
            device_id = as_id(record.get("id"))
            if product_id not in profiles or device_id is None:
                continue
            profile = profiles[product_id]
            model = as_text(record.get("productName")) or profile.name
            name = as_text(record.get("nickName")) or as_text(record.get("className"))
            devices[device_id] = Device(device_id, product_id, name or model, model)
        return tuple(devices.values())

    async def async_read(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> JsonObject:
        """Get an object from a device or program endpoint."""
        data = await self._request("GET", path, params=params)
        if not isinstance(data, dict):
            raise InvalidResponse
        return data

    async def async_read_list(self, path: str, params: Mapping[str, str]) -> list[Any]:
        """Get a list from a scoped account endpoint."""
        data = await self._request("GET", path, params=params)
        if not isinstance(data, list):
            raise InvalidResponse
        return data

    async def async_write(self, command: Request) -> Any:
        """Send a single write without replaying a device command."""
        return await self._request(
            command.method, command.path, params=command.query, body=command.body
        )
