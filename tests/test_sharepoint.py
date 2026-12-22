"""Mocked tests for the read-only Microsoft Graph SharePoint client."""

import unittest

from engine.sharepoint import (
    GRAPH_SCOPE,
    SharePointAPIError,
    SharePointAuthenticationError,
    SharePointGraphClient,
    SharePointSchemaError,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self.payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self.payload


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeMSAL:
    def __init__(self, result=None):
        self.result = result or {"access_token": "mock-token"}
        self.calls = []

    def acquire_token_for_client(self, scopes):
        self.calls.append(scopes)
        return self.result


def client(http=None, auth=None, sleep_fn=lambda _seconds: None, **kwargs):
    auth = auth or FakeMSAL()
    captured = {}

    def factory(**settings):
        captured.update(settings)
        return auth

    instance = SharePointGraphClient(
        tenant_id="tenant",
        client_id="client",
        client_secret="secret",
        site_id="example.sharepoint.com,site,web",
        list_id="list-id",
        http=http or FakeHTTP([]),
        msal_app_factory=factory,
        sleep_fn=sleep_fn,
        **kwargs,
    )
    instance._captured_auth_settings = captured
    return instance, auth


class SharePointClientTests(unittest.TestCase):
    def test_authentication_uses_client_credentials_and_cached_msal_app(self):
        instance, auth = client()
        self.assertEqual(instance.authenticate(), "mock-token")
        self.assertEqual(instance.authenticate(), "mock-token")
        self.assertEqual(auth.calls, [[GRAPH_SCOPE], [GRAPH_SCOPE]])
        self.assertEqual(instance._captured_auth_settings["client_credential"], "secret")

    def test_authentication_failure_does_not_return_or_log_a_token(self):
        instance, _ = client(auth=FakeMSAL({"error": "invalid_client", "error_description": "Bad secret"}))
        with self.assertRaisesRegex(SharePointAuthenticationError, "invalid_client"):
            instance.authenticate()

    def test_missing_secret_is_reported_as_configuration_error(self):
        instance = SharePointGraphClient(
            tenant_id="tenant", client_id="client", client_secret="", site_id="site", list_id="list"
        )
        with self.assertRaisesRegex(Exception, "AZURE_CLIENT_SECRET"):
            instance.authenticate()

    def test_403_permission_error_is_not_retried(self):
        http = FakeHTTP([FakeResponse(403, {"error": {"code": "accessDenied", "message": "Denied"}})])
        instance, _ = client(http=http)
        with self.assertRaises(SharePointAPIError) as caught:
            instance.get_site()
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(len(http.calls), 1)

    def test_401_clears_cached_token_and_retries_once(self):
        auth = FakeMSAL()
        http = FakeHTTP([
            FakeResponse(401, {"error": {"message": "Expired"}}),
            FakeResponse(200, {"id": "ok"}),
        ])
        instance, _ = client(http=http, auth=auth)
        self.assertEqual(instance.get_site()["id"], "ok")
        self.assertEqual(len(auth.calls), 2)

    def test_list_items_follow_all_pages(self):
        base = "https://graph.microsoft.com/v1.0/sites/example.sharepoint.com,site,web/lists/list-id/items"
        http = FakeHTTP([
            FakeResponse(200, {"value": [{"id": "1"}], "@odata.nextLink": base + "?page=2"}),
            FakeResponse(200, {"value": [{"id": "2"}]}),
        ])
        instance, _ = client(http=http)
        self.assertEqual([item["id"] for item in instance.get_list_items()], ["1", "2"])
        self.assertEqual(http.calls[0][1]["params"]["$top"], 100)
        self.assertIsNone(http.calls[1][1]["params"])

    def test_empty_list_returns_empty_collection(self):
        instance, _ = client(http=FakeHTTP([FakeResponse(200, {"value": []})]))
        self.assertEqual(instance.get_list_items(), [])

    def test_stored_filter_uses_confirmed_internal_name(self):
        instance, _ = client(http=FakeHTTP([
            FakeResponse(200, {"value": [{"name": "IntakeStatus", "displayName": "Intake Status", "indexed": True}]}),
            FakeResponse(200, {"value": [{"id": "4", "fields": {"IntakeStatus": "Stored"}}]}),
        ]))
        self.assertEqual(instance.get_stored_items(), [{"id": "4", "fields": {"IntakeStatus": "Stored"}}])
        self.assertEqual(instance.http.calls[1][1]["params"]["$filter"], "fields/IntakeStatus eq 'Stored'")

    def test_invalid_or_missing_intake_status_column_is_not_guessed(self):
        instance, _ = client(http=FakeHTTP([FakeResponse(200, {"value": [{"name": "Status", "displayName": "Status"}]})]))
        with self.assertRaises(SharePointSchemaError):
            instance.get_stored_items()

    def test_unsafe_internal_column_name_is_not_used_in_filter(self):
        instance, _ = client(http=FakeHTTP([
            FakeResponse(200, {"value": [{"name": "Intake Status", "displayName": "IntakeStatus"}]})
        ]))
        with self.assertRaises(SharePointSchemaError):
            instance.get_stored_items()

    def test_unsupported_stored_filter_falls_back_to_complete_local_filter(self):
        instance, _ = client(http=FakeHTTP([
            FakeResponse(200, {"value": [{"name": "IntakeStatus", "displayName": "Intake Status"}]}),
            FakeResponse(400, {"error": {"message": "Filter is unsupported"}}),
            FakeResponse(200, {"value": [{"id": "1", "fields": {"IntakeStatus": "Stored"}}, {"id": "2", "fields": {"IntakeStatus": "New"}}]}),
        ]))
        self.assertEqual([item["id"] for item in instance.get_stored_items()], ["1"])

    def test_rate_limit_respects_retry_after(self):
        sleeps = []
        http = FakeHTTP([
            FakeResponse(429, {"error": {"message": "Slow down"}}, {"Retry-After": "3"}),
            FakeResponse(200, {"id": "ok"}),
        ])
        instance, _ = client(http=http, sleep_fn=sleeps.append)
        self.assertEqual(instance.get_site()["id"], "ok")
        self.assertEqual(sleeps, [3.0])

    def test_rejects_untrusted_pagination_urls(self):
        instance, _ = client()
        with self.assertRaises(SharePointAPIError):
            instance._get("https://attacker.invalid/steal-token")


if __name__ == "__main__":
    unittest.main()
