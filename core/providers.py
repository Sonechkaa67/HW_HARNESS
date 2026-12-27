import os
import tempfile
from pathlib import Path
import time
import uuid
import threading
import hashlib
import math
from email.utils import parsedate_to_datetime

import requests


class ProviderError(RuntimeError):
    pass


class Busy(ProviderError):
    def __init__(
        self, message="GigaChat ограничил число запросов.", *, retry_after=None
    ):
        self.retry_after = retry_after
        super().__init__(message)


class OutputLimit(ProviderError):
    pass


def _retry_after(value):
    """Return the server's requested delay in seconds, never guess a reset time."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is not None:
            return max(0, math.ceil(when.timestamp() - time.time()))
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return None


def _post(url, *, session=None, timeout=(15, 150), **kwargs):
    try:
        transport = session if session is not None else requests
        res = transport.post(url, timeout=timeout, allow_redirects=False, **kwargs)
    except requests.exceptions.SSLError:
        raise ProviderError(
            "Ошибка TLS. Проверьте сертификаты сервера и настройки GigaChat."
        ) from None
    except requests.exceptions.Timeout:
        raise ProviderError("Истекло время ожидания ответа GigaChat.") from None
    except requests.exceptions.RequestException:
        raise ProviderError(
            "Не удалось соединиться с API. Проверьте сеть и повторите попытку."
        ) from None
    if res.status_code == 429:
        delay = _retry_after(res.headers.get("Retry-After"))
        hint = (
            f"Повторите через {delay} с." if delay is not None else "Повторите позже."
        )
        raise Busy(f"GigaChat ограничил число запросов. {hint}", retry_after=delay)
    if not 200 <= res.status_code < 300:
        hints = {
            400: "Проверьте модель, размер запроса и настройки.",
            401: "Проверьте ключ и Scope.",
            403: "Проверьте права, регион и доступ к модели.",
        }
        raise ProviderError(
            f'API вернул HTTP {res.status_code}. {hints.get(res.status_code, "Попробуйте позже.")}'
        )
    try:
        data = res.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except ValueError:
        raise ProviderError("API вернул ответ не в JSON.") from None


class Client:
    def __init__(self, provider: str, key: str, model: str, scope="GIGACHAT_API_PERS"):
        if provider != "GigaChat":
            raise ProviderError("Неизвестный провайдер.")
        self.provider, self.key, self.model, self.scope = (
            provider,
            key.strip(),
            model.strip(),
            scope.strip(),
        )
        self.token, self.expires = "", 0
        self.actual_models = set()
        self.lock = threading.Lock()
        self.cache = None
        self.usage = {
            "requests": 0,
            "reported_requests": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "seconds": 0.0,
            "auth_seconds": 0.0,
            "calls": [],
        }
        if not self.key:
            raise ProviderError("Введите ключ API.")
        if self.scope != "GIGACHAT_API_PERS":
            raise ProviderError(
                "Эта версия рассчитана на личный некоммерческий тариф GIGACHAT_API_PERS."
            )
        # On hosted instances the operator can supply the public CA as PEM.
        # Only the certificate bundle touches disk, never credentials or requests.
        self._cert_dir = None
        self._ca = os.getenv("GIGACHAT_CA_BUNDLE") or True
        pem = os.getenv("GIGACHAT_CA_PEM", "").strip()
        if self._ca is True and pem:
            if "-----BEGIN CERTIFICATE-----" not in pem or "PRIVATE KEY" in pem:
                raise ProviderError("Проверьте формат сертификата GIGACHAT_CA_PEM.")
            self._cert_dir = tempfile.TemporaryDirectory()
            try:
                bundle = Path(self._cert_dir.name) / "roots.pem"
                bundle.write_bytes(
                    Path(requests.certs.where()).read_bytes()
                    + b"\n"
                    + pem.encode("ascii")
                    + b"\n"
                )
                self._ca = str(bundle)
            except (OSError, UnicodeError) as exc:
                self._cert_dir.cleanup()
                raise ProviderError(
                    "Не удалось загрузить сертификаты GigaChat."
                ) from exc
        self.session = requests.Session()

    def close(self):
        try:
            self.session.close()
        finally:
            if self._cert_dir:
                self._cert_dir.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _verify(self):
        return self._ca

    def _access(self):
        if self.token and time.time() < self.expires:
            return self.token
        key = self.key.removeprefix("Basic ").strip()
        started = time.monotonic()
        try:
            data = _post(
                "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
                session=self.session,
                timeout=(15, 30),
                headers={
                    "Authorization": f"Basic {key}",
                    "RqUID": str(uuid.uuid4()),
                    "Accept": "application/json",
                },
                data={"scope": self.scope},
                verify=self._verify(),
            )
        finally:
            self.usage["auth_seconds"] += time.monotonic() - started
        self.token = data.get("access_token", "")
        if not isinstance(self.token, str) or not self.token:
            raise ProviderError("Не получен токен GigaChat.")
        self.expires = time.time() + 1200
        return self.token

    def cache_key(self, system, user):
        return hashlib.sha256(
            (self.model + "\0" + system + "\0" + user).encode()
        ).hexdigest()

    def discard(self, system, user):
        with self.lock:
            if self.cache is not None:
                self.cache.pop(self.cache_key(system, user), None)

    def complete(self, system, user):
        url = "https://api.giga.chat/v1/chat/completions"
        fingerprint = self.cache_key(system, user)
        with self.lock:
            if self.cache is not None and fingerprint in self.cache:
                text, model = self.cache[fingerprint]
                self.actual_models.add(model)
                self.usage["cached"] = self.usage.get("cached", 0) + 1
                self.usage["calls"].append({"status": "cached", "seconds": 0.0})
                return text
            token, verify = self._access(), self._verify()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.1,
            "max_tokens": 6000,
            "stream": False,
        }
        started = time.monotonic()
        # Never include prompts, replies, headers or credentials in timing records.
        record = {"status": "error"}
        with self.lock:
            self.usage["requests"] += 1
            self.usage["calls"].append(record)
        try:
            data = _post(
                url,
                session=self.session,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                json=payload,
                verify=verify,
            )
            result = self._consume(data, fingerprint, record)
            record["status"] = "ok"
            return result
        except Busy as exc:
            record["status"] = "rate_limit"
            if exc.retry_after is not None:
                record["retry_after"] = exc.retry_after
            raise
        except OutputLimit:
            record["status"] = "incomplete"
            raise
        finally:
            with self.lock:
                record["seconds"] = time.monotonic() - started
                self.usage["seconds"] += record["seconds"]

    def _consume(self, data, fingerprint, record):
        with self.lock:
            usage = data.get("usage")
            if isinstance(usage, dict):
                fields = ("prompt_tokens", "completion_tokens", "total_tokens")
                if all(type(usage.get(k)) is int and usage[k] >= 0 for k in fields):
                    self.usage["reported_requests"] += 1
                    for k in fields:
                        self.usage[k] += usage[k]
                        record[k] = usage[k]
        try:
            choice = data["choices"][0]
            if not isinstance(choice, dict):
                raise ValueError()
            if choice.get("finish_reason") == "length":
                raise OutputLimit("Ответ обрезан.")
            if choice.get("finish_reason") == "content_filter":
                raise ProviderError(
                    "Ответ обрезан или заблокирован. Уменьшите объём документов."
                )
            result = choice["message"]["content"]
            if not isinstance(result, str) or not result.strip():
                raise ValueError()
            model = data.get("model") or self.model
            if not isinstance(model, str):
                raise ValueError()
            with self.lock:
                self.actual_models.add(model)
                if self.cache is not None:
                    self.cache[fingerprint] = (result, model)
            return result
        except (KeyError, IndexError, TypeError, ValueError):
            raise OutputLimit("API не вернул текст ответа.") from None
