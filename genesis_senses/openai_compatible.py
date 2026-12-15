"""Network opt-in transcription adapter for a caller's OpenAI-compatible endpoint."""

from array import array
from hashlib import sha256
from io import BytesIO
from secrets import token_hex
import wave

from .errors import SensesError as _ProviderError

from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from ipaddress import ip_address
import json
from math import isfinite
import os
import re
from socket import SHUT_RDWR
import ssl
from threading import Timer
from time import monotonic
from urllib.parse import unquote, urlsplit


_PROVIDER = "openai-compatible"
_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_RESPONSE_LENGTH = re.compile(r"[0-9]{1,12}")


def _require(condition, code, message):
    if not condition:
        raise _ProviderError(code, message)


def _json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON key")
        value[key] = item
    return value


def _invalid_constant(_):
    raise ValueError("Invalid JSON number")


def _interrupt(transport):
    try:
        transport.shutdown(SHUT_RDWR)
    except OSError:
        pass


def _read_response(response):
    _require(200 <= response.status < 300, "unavailable", "The provider rejected the request.")
    _require(response.getheader("Content-Encoding", "identity").lower() == "identity",
             "unavailable", "The provider used an unsupported response encoding.")
    lengths = response.headers.get_all("Content-Length", [])
    transfer = response.getheader("Transfer-Encoding")
    _require(len(lengths) <= 1 and (transfer is None or (transfer.lower() == "chunked" and not lengths)),
             "unavailable", "The provider returned invalid response framing.")
    length = None
    if lengths:
        _require(_RESPONSE_LENGTH.fullmatch(lengths[0]), "unavailable", "The provider returned an invalid response length.")
        length = int(lengths[0])
        _require(length <= _MAX_RESPONSE_BYTES, "limit", "The provider response exceeds the size limit.")
    raw = response.read(_MAX_RESPONSE_BYTES + 1)
    _require(len(raw) <= _MAX_RESPONSE_BYTES, "limit", "The provider response exceeds the size limit.")
    _require(length is None or length == len(raw), "unavailable", "The provider returned an incomplete response.")
    return raw


@dataclass(frozen=True)
class _Endpoint:
    scheme: str
    host: str
    port: int
    authority: str
    prefix: str
    key_env: str | None
    timeout: float

    def post(self, resource, body, content_type):
        headers = {"Host": self.authority, "Content-Type": content_type, "Accept": "application/json",
                   "Accept-Encoding": "identity", "Connection": "close"}
        if self.key_env is not None:
            key = os.environ.get(self.key_env)
            _require(key and len(key) <= 4096 and all("!" <= char <= "~" for char in key), "unavailable",
                     "The configured provider credential is missing or invalid.")
            headers["Authorization"] = "Bearer " + key

        try:
            raw = self._post(resource, body, headers)
        except _ProviderError:
            raise
        except (OSError, HTTPException, ValueError):
            raise _ProviderError("unavailable", "The provider connection failed or timed out.") from None
        try:
            response = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            raise _ProviderError("unavailable", "The provider returned an invalid JSON response.") from None
        _require(type(response) is dict, "unavailable", "The provider returned an invalid JSON response.")
        return response

    def _post(self, resource, body, headers):
        # HTTPConnection connects directly, without environment proxy discovery or redirects.
        if self.scheme == "https":
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            connection = HTTPSConnection(self.host, self.port, timeout=self.timeout, context=context)
        else:
            connection = HTTPConnection(self.host, self.port, timeout=self.timeout)
        deadline = monotonic() + self.timeout
        with closing(connection):
            connection.connect()
            transport = connection.sock
            remaining = deadline - monotonic()
            _require(remaining > 0, "unavailable", "The provider connection timed out.")
            transport.settimeout(remaining)
            timer = Timer(remaining, _interrupt, (transport,))
            timer.daemon = True
            timer.start()
            try:
                connection.request("POST", self.prefix + resource, body=body, headers=headers)
                with closing(connection.getresponse()) as response:
                    raw = _read_response(response)
                _require(monotonic() <= deadline, "unavailable", "The provider connection timed out.")
                return raw
            finally:
                timer.cancel()
                timer.join()


def _endpoint(value, key_env, timeout):
    bad_endpoint = "Expected an explicit HTTPS or loopback HTTP API base URL."
    _require(type(value) is str and 0 < len(value) <= 2048 and all("!" <= char <= "~" for char in value)
             and not any(char in value for char in "\\?#"), "invalid_request", bad_endpoint)
    try:
        url = urlsplit(value)
        explicit_port = url.port
        host = url.hostname
        path = unquote(url.path, errors="strict")
    except ValueError:
        raise _ProviderError("invalid_request", bad_endpoint) from None
    _require(url.scheme in ("https", "http") and host and url.username is None and url.password is None
             and explicit_port != 0 and "%" not in host, "invalid_request", bad_endpoint)
    _require(not re.search(r"%(?![A-Fa-f0-9]{2})", url.path) and "//" not in path
             and "\\" not in path and all(ord(char) >= 32 and ord(char) != 127 for char in path)
             and not {".", ".."}.intersection(path.split("/")), "invalid_request", bad_endpoint)
    try:
        address = ip_address(host)
    except ValueError:
        address = None
        _require("[" not in url.netloc and len(host) <= 253
                 and all(_DNS_LABEL.fullmatch(label) for label in host.split(".")), "invalid_request", bad_endpoint)
    if url.scheme == "http":
        _require(host == "localhost" or (address is not None and address.is_loopback), "invalid_request", bad_endpoint)
    _require(key_env is None or (type(key_env) is str and _ENVIRONMENT_NAME.fullmatch(key_env)),
             "invalid_request", "Invalid provider credential environment name.")
    _require(type(timeout) in (int, float) and 0 < timeout <= 120,
             "invalid_request", "Provider timeout must be greater than zero and at most 120 seconds.")
    authority = f"[{host}]" if address is not None and address.version == 6 else host
    port_pattern = r":[0-9]+" if explicit_port is not None else ""
    _require(re.fullmatch(re.escape(authority) + port_pattern, url.netloc.lower()), "invalid_request", bad_endpoint)
    if explicit_port is not None:
        authority += f":{explicit_port}"
    port = explicit_port or (443 if url.scheme == "https" else 80)
    # Plain HTTP must never depend on DNS or an ambient localhost mapping.
    target = "127.0.0.1" if url.scheme == "http" and host == "localhost" else host
    return _Endpoint(url.scheme, target, port, authority, url.path.rstrip("/"), key_env, float(timeout))


def _configuration(config, extra_fields=(), extra_options=()):
    required = {"provider", "model", "options"}
    _require(type(config) is dict and required <= config.keys() <= required | {"device", *extra_fields}
             and config["provider"] == _PROVIDER and config.get("device", "remote") == "remote",
             "invalid_request", "Invalid OpenAI-compatible provider configuration.")
    model = config["model"]
    _require(type(model) is str and model.strip() and len(model) <= 256 and model.isprintable(),
             "invalid_request", "Expected an explicit provider model.")
    options = config["options"]
    _require(type(options) is dict and "base_url" in options
             and options.keys() <= {"base_url", "api_key_env", "timeout", *extra_options},
             "invalid_request", "Invalid OpenAI-compatible provider options.")
    key_env = options.get("api_key_env")
    _require("api_key_env" not in options or type(key_env) is str,
             "invalid_request", "Invalid provider credential environment name.")
    adapter = _endpoint(options["base_url"], key_env, options.get("timeout", 30))
    return model, options, adapter


_MAX_RESPONSE_BYTES = 1024 * 1024
_RATE = 16000
_MAX_SAMPLES = _RATE * 120
_LANGUAGE = re.compile(r"[A-Za-z]{2}")


def _wav(samples, sample_rate):
    _require(type(sample_rate) is int and sample_rate == _RATE,
             "invalid_request", "Expected audio at 16000 samples per second.")
    message = "Expected contiguous, normalized mono float32 audio."
    try:
        native = memoryview(samples)
    except (TypeError, ValueError):
        raise _ProviderError("invalid_request", message) from None
    with native:
        _require(native.ndim == 1 and native.c_contiguous and native.format == "f" and native.itemsize == 4,
                 "invalid_request", message)
        _require(len(native) <= _MAX_SAMPLES, "limit", "The provider audio window exceeds 120 seconds.")
        _require(len(native) > 0, "invalid_request", "The provider audio window is empty.")
        pcm = array("h")
        for sample in native:
            _require(isfinite(sample) and -1 <= sample <= 1, "invalid_request", message)
            pcm.append(min(32767, round(sample * 32768)))
    output = BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(_RATE)
        file.writeframes(pcm.tobytes())
    return output.getvalue()


def _multipart(model, language, wav):
    boundary = "genesis-" + token_hex(16)
    marker = b"--" + boundary.encode("ascii")
    fields = {"model": model, "response_format": "json"}
    if language is not None:
        fields["language"] = language
    parts = []
    for name, value in fields.items():
        header = f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii")
        parts.extend((marker, b"\r\n", header, value.encode("utf-8"), b"\r\n"))
    parts.extend((marker, b"\r\n", b'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                  b"Content-Type: audio/wav\r\n\r\n", wav, b"\r\n", marker, b"--\r\n"))
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class _Transcriber:
    name = _PROVIDER

    def __init__(self, model, endpoint):
        self._model = model
        self._endpoint = endpoint
        binding = f"{endpoint.scheme}://{endpoint.authority}{endpoint.prefix}\n{model}".encode("utf-8")
        self.revision = "adapter-v1-" + sha256(binding).hexdigest()

    def transcribe(self, samples, *, sample_rate, language):
        """Send only the supplied audio window and return the provider's transcript."""
        _require(language is None or type(language) is str, "invalid_request", "Invalid transcription language.")
        if language not in (None, "auto"):
            _require(_LANGUAGE.fullmatch(language), "invalid_request", "Expected a two-letter transcription language or auto.")
            language = language.lower()
        else:
            language = None
        body, content_type = _multipart(self._model, language, _wav(samples, sample_rate))
        result = self._endpoint.post("/audio/transcriptions", body, content_type)
        text = result.get("text")
        message = "The provider returned an invalid transcription."
        _require(type(text) is str and all(ord(char) >= 32 or char in "\t\r\n" for char in text),
                 "unavailable", message)
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise _ProviderError("unavailable", message) from None
        return text


def create(config):
    """Build an offline configuration after the caller grants network access."""
    model, _, endpoint = _configuration(config)
    return _Transcriber(model, endpoint)
