"""Offline transport checks. No real credentials or network calls."""

import json
from unittest.mock import Mock

import pytest
import requests

from core import providers


def response(data, status=200, **headers):
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers)
    r._content = json.dumps(data).encode()
    return r


@pytest.fixture
def transport(monkeypatch):
    session = Mock()
    monkeypatch.setattr(providers.requests, "Session", lambda: session)
    return session


def chat(finish="stop"):
    return response(
        {
            "choices": [
                {"message": {"content": "private reply"}, "finish_reason": finish}
            ],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9},
        }
    )


def test_session_and_usage(transport):
    transport.post.side_effect = [
        response({"access_token": "private token"}),
        chat(),
        chat(),
    ]
    with providers.Client("GigaChat", "private key", "test") as client:
        for question in ("private case", "private second step"):
            client.complete("private instruction", question)
    transport.close.assert_called_once()
    assert transport.post.call_count == 3
    auth, first, second = transport.post.call_args_list
    assert auth.kwargs["timeout"] == (15, 30)
    for call in first, second:
        assert call.kwargs["timeout"] == (15, 150)
        assert call.kwargs["allow_redirects"] is False
        assert call.kwargs["headers"]["Authorization"] == "Bearer private token"
        assert call.kwargs["json"]["max_tokens"] == 6000
    usage = client.usage
    assert usage["total_tokens"] == 18
    assert usage["auth_seconds"] >= 0
    assert usage["seconds"] == sum(c["seconds"] for c in usage["calls"])
    assert [c["total_tokens"] for c in usage["calls"]] == [9, 9]
    assert "private" not in json.dumps(usage)


@pytest.mark.parametrize(
    "header, delay",
    [("7", 7), ("Thu, 01 Jan 1970 00:00:16 GMT", 6), ("bad", None), (None, None)],
)
def test_rate_limit_stops_without_retry(monkeypatch, transport, header, delay):
    monkeypatch.setattr(providers.time, "time", lambda: 10)
    headers = {"Retry-After": header} if header else {}
    busy = response(
        {}, 429, **headers, **{"Set-Cookie": "secret", "Keep-Alive": "timeout=15"}
    )
    transport.post.side_effect = [response({"access_token": "secret"}), busy]
    with providers.Client("GigaChat", "secret", "test") as client:
        with pytest.raises(providers.Busy) as err:
            client.complete("instruction", "case")
    assert transport.post.call_count == 2
    assert err.value.retry_after == delay
    assert "secret" not in str(err.value) + json.dumps(client.usage)
    (call,) = client.usage["calls"]
    assert call["status"] == "rate_limit" and call.get("retry_after") == delay


def test_cached_reply_can_be_invalidated(transport):
    transport.post.side_effect = [response({"access_token": "secret"}), chat(), chat()]
    with providers.Client("GigaChat", "secret", "test") as client:
        client.cache = {}
        client.complete("s", "q")
        client.complete("s", "q")
        client.discard("s", "q")
        client.complete("s", "q")
        assert client.usage["total_tokens"] == 18
        assert [c["status"] for c in client.usage["calls"]] == ["ok", "cached", "ok"]


def test_output_limit_still_counts_tokens(transport):
    transport.post.side_effect = [response({"access_token": "secret"}), chat("length")]
    with providers.Client("GigaChat", "secret", "test") as client:
        client.cache = {}
        with pytest.raises(providers.OutputLimit):
            client.complete("s", "q")
        assert not client.cache
        assert client.usage["calls"][0]["status"] == "incomplete"
        assert client.usage["total_tokens"] == 9


def test_network_failure_hides_private_request(transport):
    transport.post.side_effect = [
        response({"access_token": "secret"}),
        requests.Timeout("secret"),
    ]
    with providers.Client("GigaChat", "secret", "test") as client:
        with pytest.raises(providers.ProviderError) as err:
            client.complete("s", "q")
        assert "secret" not in str(err.value)
        assert client.usage["calls"][0]["status"] == "error"
        assert transport.post.call_count == 2


def test_cloud_ca_is_local_to_client(monkeypatch, transport):
    from pathlib import Path

    monkeypatch.delenv("GIGACHAT_CA_BUNDLE", raising=False)
    roots = Path(requests.certs.where()).read_text()
    pem = (
        roots[roots.index("-----BEGIN CERTIFICATE-----") :].split(
            "-----END CERTIFICATE-----"
        )[0]
        + "-----END CERTIFICATE-----"
    )
    monkeypatch.setenv("GIGACHAT_CA_PEM", pem)
    transport.post.side_effect = [response({"access_token": "secret"}), chat()]
    with providers.Client("GigaChat", "secret", "test") as client:
        client.complete("s", "q")
        path = Path(client._verify())
        assert path.read_text().strip().endswith(pem)
        assert all(
            c.kwargs["verify"] == str(path) for c in transport.post.call_args_list
        )
    assert not path.exists()
