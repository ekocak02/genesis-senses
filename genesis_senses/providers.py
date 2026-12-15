"""Validate host-selected transcribers and resolve trusted factories lazily."""

from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from importlib.metadata import entry_points
import json
from math import isfinite
from pathlib import Path
import re

from .errors import ERROR_CODES, SensesError


_GROUP = "genesis_senses.transcribers"
_PLUGIN = re.compile(r"plugin:([A-Za-z0-9][A-Za-z0-9_.-]{0,127})")
_NATIVE = {"whisper", "kulak-tdt", "zipformer-rnnt"}
_FACTORIES = {"transformers": ".transformers_asr", "openai-compatible": ".openai_compatible"}
_LEGACY = {"asr_backend", "asr_model", "asr_device", "asr_threads"}
_FIELDS = {"provider", "model", "device", "options"}
_MAX_TEXT_BYTES = 65_536


def _invalid():
    return SensesError("invalid_request", "Invalid trusted transcriber configuration.")


def _string(value, maximum):
    return type(value) is str and 0 < len(value) <= maximum and bool(value.strip()) and "\0" not in value


def _json_data(value):
    if type(value) is dict:
        return all(type(key) is str and _json_data(item) for key, item in value.items())
    if type(value) is list:
        return all(_json_data(item) for item in value)
    if type(value) is float:
        return isfinite(value)
    return type(value) in (str, int, bool) or value is None


def _configuration(config):
    if (type(config) is not dict or not config.keys() <= _FIELDS or not _string(config.get("provider"), 135)
            or ("model" in config and not _string(config["model"], 4096))
            or ("device" in config and not _string(config["device"], 64))
            or ("options" in config and type(config["options"]) is not dict)
            or not _json_data(config)):
        raise _invalid()
    try:
        raw = json.dumps(config, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise _invalid() from None
    if len(raw) > _MAX_TEXT_BYTES:
        raise _invalid()
    return json.loads(raw)


def _error_code(error, built_in):
    if built_in and isinstance(error, SensesError) and type(error.code) is str and error.code in ERROR_CODES:
        return error.code
    return "unavailable"


@dataclass(frozen=True)
class _Transcriber:
    name: str
    revision: str
    callback: Callable[..., str] = field(repr=False)
    built_in: bool = False

    def decode(self, samples, *, sample_rate, language):
        try:
            value = self.callback(samples, sample_rate=sample_rate, language=language)
        except (Exception, SystemExit) as error:
            raise SensesError(_error_code(error, self.built_in),
                              "The selected transcriber could not process this interval.") from None
        try:
            if (type(value) is str and len(value) <= _MAX_TEXT_BYTES and len(value.encode("utf-8")) <= _MAX_TEXT_BYTES
                    and all(ord(char) >= 32 or char in "\t\r\n" for char in value) and "\x7f" not in value):
                return value.strip()
        except UnicodeError:
            pass
        raise SensesError("unavailable", "The selected transcriber returned invalid text.")


def _checked(instance, *, code, built_in=False):
    try:
        name, revision, callback = instance.name, instance.revision, instance.transcribe
        if _string(name, 128) and name.isprintable() and _string(revision, 256) and revision.isprintable() and callable(callback):
            name.encode("utf-8")
            revision.encode("utf-8")
            return _Transcriber(name, revision, callback, built_in)
    except (Exception, SystemExit):
        pass
    raise SensesError(code, "The selected transcriber does not implement the required interface.")


@dataclass(frozen=True)
class Selection:
    binding: tuple = field(repr=False)
    config: dict | None = field(default=None, repr=False)
    direct: _Transcriber | None = None

    @property
    def provider(self):
        if self.direct is not None:
            return "injected"
        name = self.config["provider"]
        return "plugin" if _PLUGIN.fullmatch(name) else name

    def load(self):
        if self.direct is not None:
            return self.direct
        provider = self.config["provider"]
        built_in = provider in _FACTORIES
        try:
            if built_in:
                factory = import_module(_FACTORIES[provider], __package__).create
            else:
                name = _PLUGIN.fullmatch(provider).group(1)
                entry, = (point for point in entry_points(group=_GROUP) if point.name == name)
                factory = entry.load()
            instance = factory(self.config)
        except (Exception, SystemExit) as error:
            raise SensesError(_error_code(error, built_in), "The selected transcriber could not be initialized.") from None
        return _checked(instance, code="unavailable", built_in=built_in)


def configure(settings, *, transcriber, provider_config, trust_provider_code, allow_provider_network):
    """Bind a host selection without importing or running an external factory."""
    if type(trust_provider_code) is not bool or type(allow_provider_network) is not bool:
        raise _invalid()
    permissions = (trust_provider_code, allow_provider_network)
    if provider_config is None:
        if any(permissions):
            raise _invalid()
        if transcriber is None:
            return None
        if settings.keys() & _LEGACY:
            raise _invalid()
        instance = _checked(transcriber, code="invalid_request")
        return Selection(("direct", instance.name, instance.revision), direct=instance)

    if transcriber is not None or settings.keys() & _LEGACY:
        raise _invalid()
    config = _configuration(provider_config)
    provider = config["provider"]
    plugin = _PLUGIN.fullmatch(provider) is not None
    if not plugin and provider not in _NATIVE and provider not in _FACTORIES:
        raise _invalid()
    network = provider == "openai-compatible"
    if permissions != (plugin, network):
        if (trust_provider_code and not plugin) or (allow_provider_network and not network):
            raise _invalid()
        if plugin:
            raise SensesError("denied", "Loading an installed transcriber plugin requires explicit code trust.")
        raise SensesError("denied", "The selected transcriber requires explicit network permission.")
    if provider in _NATIVE:
        options = config.get("options", {})
        model = config.get("model")
        device = config.get("device", "cpu")
        threads = options.get("threads", 4)
        devices = ("cpu", "cuda") if provider == "whisper" else ("cpu",)
        if (model is None or not Path(model).is_absolute() or device not in devices
                or options.keys() - {"threads"} or type(threads) is not int or not 1 <= threads <= 32):
            raise _invalid()
        settings.update(asr_backend=provider, asr_model=model, asr_device=device, asr_threads=threads)
        return None
    return Selection(("configured", config, permissions), config=config)
