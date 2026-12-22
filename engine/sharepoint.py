"""Read-only Microsoft Graph access for the LCDA SharePoint intake list."""

from __future__ import annotations

import email.utils
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlparse

import msal
import requests

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

DEFAULT_TENANT_ID = "864579c5-ec27-403b-a200-aa65bba01223"
DEFAULT_CLIENT_ID = "60623847-db5e-43e3-b2b3-78d493e52a08"
DEFAULT_SITE_ID = (
    "epicdesignersltd.sharepoint.com,"
    "e38cb898-fdb6-4827-8ea5-638002d2482e,"
    "f570c693-58f6-40c3-a0af-a5b81eb7cae8"
)
DEFAULT_LIST_ID = "bdbb2459-4145-45f3-882c-22572b8fc8e0"
GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"


class SharePointError(RuntimeError):
    """Base class for safe, user-facing SharePoint integration errors."""


class SharePointConfigurationError(SharePointError):
    pass


class SharePointAuthenticationError(SharePointError):
    pass


class SharePointAPIError(SharePointError):
    def __init__(self, status_code: int, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class SharePointSchemaError(SharePointError):
    pass


class SharePointGraphClient:
    """MSAL client-credentials and read-only Graph API wrapper.

    The MSAL application caches the access token in memory. Retry sleeps and
    transport are injectable to keep the API behavior straightforward to test.
    """

    def __init__(
        self,
        tenant_id: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        site_id: Optional[str] = None,
        list_id: Optional[str] = None,
        http: Any = requests,
        msal_app_factory: Callable[..., Any] = msal.ConfidentialClientApplication,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
    ):
        self.tenant_id = tenant_id if tenant_id is not None else os.getenv("AZURE_TENANT_ID", DEFAULT_TENANT_ID)
        self.client_id = client_id if client_id is not None else os.getenv("AZURE_CLIENT_ID", DEFAULT_CLIENT_ID)
        self.client_secret = client_secret if client_secret is not None else os.getenv("AZURE_CLIENT_SECRET")
        self.site_id = site_id if site_id is not None else os.getenv("SHAREPOINT_SITE_ID", DEFAULT_SITE_ID)
        self.list_id = list_id if list_id is not None else os.getenv("SHAREPOINT_LIST_ID", DEFAULT_LIST_ID)
        self.http = http
        self.msal_app_factory = msal_app_factory
        self.sleep_fn = sleep_fn
        self.max_retries = max(0, max_retries)
        self._auth_lock = threading.RLock()
        self._msal_app = None

    @property
    def configured(self) -> bool:
        return bool(self.tenant_id and self.client_id and self.client_secret and self.site_id and self.list_id)

    def _require_config(self) -> None:
        missing = []
        for env_name, value in (
            ("AZURE_TENANT_ID", self.tenant_id),
            ("AZURE_CLIENT_ID", self.client_id),
            ("AZURE_CLIENT_SECRET", self.client_secret),
            ("SHAREPOINT_SITE_ID", self.site_id),
            ("SHAREPOINT_LIST_ID", self.list_id),
        ):
            if not value:
                missing.append(env_name)
        if missing:
            raise SharePointConfigurationError("Missing required environment variables: " + ", ".join(missing))

    def validate_configuration(self) -> None:
        """Raise a safe configuration error when required settings are missing."""
        self._require_config()

    @property
    def _base_url(self) -> str:
        return f"{GRAPH_BASE_URL}/sites/{self.site_id}/lists/{self.list_id}"

    def authenticate(self) -> str:
        """Return a cached or newly acquired application access token."""
        self._require_config()
        with self._auth_lock:
            if self._msal_app is None:
                self._msal_app = self.msal_app_factory(
                    client_id=self.client_id,
                    authority=f"https://login.microsoftonline.com/{self.tenant_id}",
                    client_credential=self.client_secret,
                )
            try:
                result = self._msal_app.acquire_token_for_client(scopes=[GRAPH_SCOPE])
            except requests.RequestException as exc:
                raise SharePointAuthenticationError("Microsoft Entra token endpoint request failed") from exc
            token = result.get("access_token") if isinstance(result, dict) else None
            if not token:
                error = result.get("error", "token_acquisition_failed") if isinstance(result, dict) else "token_acquisition_failed"
                description = result.get("error_description", "") if isinstance(result, dict) else ""
                detail = f": {description[:400]}" if description else ""
                raise SharePointAuthenticationError(f"Microsoft Entra token acquisition failed ({error}){detail}")
            return token

    def _retry_after(self, response: Any, attempt: int) -> float:
        raw = response.headers.get("Retry-After") if getattr(response, "headers", None) else None
        if raw:
            try:
                return min(30.0, max(0.0, float(raw)))
            except (TypeError, ValueError):
                try:
                    retry_at = email.utils.parsedate_to_datetime(raw)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    return min(30.0, max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds()))
                except (TypeError, ValueError, OverflowError):
                    pass
        return min(30.0, 2.0 ** attempt)

    @staticmethod
    def _error_details(response: Any) -> tuple[str, Optional[str]]:
        try:
            body = response.json()
            error = body.get("error", {}) if isinstance(body, dict) else {}
            if isinstance(error, dict):
                return str(error.get("message") or "Microsoft Graph request failed")[:500], error.get("code")
        except (ValueError, TypeError, AttributeError):
            pass
        return "Microsoft Graph request failed", None

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "graph.microsoft.com":
            raise SharePointAPIError(400, "Refusing an untrusted Microsoft Graph pagination URL")

        token = self.authenticate()
        refreshed_after_401 = False
        for attempt in range(self.max_retries + 1):
            try:
                response = self.http.get(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    params=params,
                    timeout=30,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < self.max_retries:
                    self.sleep_fn(min(30.0, 2.0 ** attempt))
                    continue
                raise SharePointAPIError(503, "Microsoft Graph network request failed after retries") from exc

            if response.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                self.sleep_fn(self._retry_after(response, attempt))
                continue
            if response.status_code == 401 and not refreshed_after_401:
                with self._auth_lock:
                    if self._msal_app is not None:
                        remove_cached_tokens = getattr(self._msal_app, "remove_tokens_for_client", None)
                        if remove_cached_tokens:
                            remove_cached_tokens()
                    self._msal_app = None
                token = self.authenticate()
                refreshed_after_401 = True
                continue
            if response.status_code >= 400:
                message, code = self._error_details(response)
                raise SharePointAPIError(response.status_code, message, code)
            try:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise SharePointAPIError(502, "Microsoft Graph returned an invalid JSON object")
                return payload
            except ValueError as exc:
                raise SharePointAPIError(502, "Microsoft Graph returned invalid JSON") from exc

        raise SharePointAPIError(503, "Microsoft Graph request failed after retries")

    def get_site(self) -> Dict[str, Any]:
        return self._get(f"{GRAPH_BASE_URL}/sites/{self.site_id}")

    def _get_collection(self, url: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        next_url: Optional[str] = url
        next_params = params
        visited = set()
        while next_url:
            if next_url in visited:
                raise SharePointAPIError(502, "Microsoft Graph returned a pagination loop")
            visited.add(next_url)
            page = self._get(next_url, next_params)
            values = page.get("value")
            if not isinstance(values, list):
                raise SharePointAPIError(502, "Microsoft Graph returned an invalid collection response")
            items.extend(item for item in values if isinstance(item, dict))
            next_url = page.get("@odata.nextLink")
            next_params = None
        return items

    def get_list_columns(self) -> List[Dict[str, Any]]:
        return self._get_collection(f"{self._base_url}/columns", {"$top": 100})

    def get_list_items(self) -> List[Dict[str, Any]]:
        return self._get_collection(
            f"{self._base_url}/items", {"$expand": "fields", "$top": 100}
        )

    def get_item(self, item_id: str) -> Dict[str, Any]:
        if not str(item_id).strip() or "/" in str(item_id):
            raise ValueError("item_id must be a non-empty SharePoint item ID")
        return self._get(f"{self._base_url}/items/{quote(str(item_id), safe='')}", {"$expand": "fields"})

    @staticmethod
    def _stored_column(columns: List[Dict[str, Any]]) -> str:
        for column in columns:
            internal_name = str(column.get("name") or "")
            display_name = str(column.get("displayName") or "")
            normalize = lambda value: re.sub(r"[^a-z0-9]", "", value.casefold())
            if "intakestatus" in (normalize(internal_name), normalize(display_name)):
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", internal_name):
                    return internal_name
                break
        raise SharePointSchemaError(
            "Could not confirm a safe SharePoint internal column name for IntakeStatus; "
            "inspect get_list_columns() before filtering Stored records."
        )

    @staticmethod
    def _is_stored(item: Dict[str, Any], column_name: str) -> bool:
        fields = item.get("fields") or {}
        value = fields.get(column_name)
        return isinstance(value, str) and value.strip().casefold() == "stored"

    def get_stored_items(self) -> List[Dict[str, Any]]:
        """Get Stored items via verified field name, with a complete local fallback."""
        internal_name = self._stored_column(self.get_list_columns())
        try:
            return self._get_collection(
                f"{self._base_url}/items",
                {
                    "$expand": "fields",
                    "$top": 100,
                    "$filter": f"fields/{internal_name} eq 'Stored'",
                },
            )
        except SharePointAPIError as exc:
            if exc.status_code != 400:
                raise
        return [item for item in self.get_list_items() if self._is_stored(item, internal_name)]

    def test_connection(self) -> Dict[str, Any]:
        """Verify token, site, list schema, and retrieve at most five sample IDs."""
        self.authenticate()
        site = self.get_site()
        columns = self.get_list_columns()
        page = self._get(
            f"{self._base_url}/items",
            {"$expand": "fields", "$top": 5},
        )
        items = page.get("value")
        if not isinstance(items, list):
            raise SharePointAPIError(502, "Microsoft Graph returned an invalid item collection")
        return {
            "site_name": site.get("displayName") or site.get("name") or "(name unavailable)",
            "list_id": self.list_id,
            "column_count": len(columns),
            "sample_item_ids": [str(item.get("id")) for item in items[:5] if isinstance(item, dict)],
        }
