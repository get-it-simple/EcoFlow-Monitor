from dataclasses import dataclass
import json
import re

from ecoflow_monitor.device_profiles import number
from ecoflow_monitor.diagnostics import normalized_field, scrub_text, sensitive_field


MAX_PREVIEW_BYTES = 1024 * 1024
MAX_PREVIEW_NODES = 4096
PathPart = str | int
SampleScalar = bool | int | float | str
SampleValue = SampleScalar | tuple[SampleScalar, ...]
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMERIC_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_PRIVATE_NAMES = frozenset({
    "accountinfo", "apisecret", "auth", "authorizationinfo", "certificate", "credentials",
    "serialno", "stationid", "user", "userinfo", "privatekey", "publickey",
})


class PreviewLimit(ValueError):
    pass


def format_path(path: tuple[PathPart, ...]) -> str:
    rendered = ""
    for part in path:
        if type(part) is int:
            rendered += f"[{part}]"
        elif _IDENTIFIER.fullmatch(part):
            rendered += ("." if rendered else "") + part
        else:
            rendered += "[" + json.dumps(part, ensure_ascii=False) + "]"
    return rendered


def _format_scalar(value: SampleScalar) -> str:
    return str(value).lower() if type(value) is bool else str(value)


@dataclass(frozen=True)
class QuotaSample:
    path: tuple[PathPart, ...]
    value: SampleValue

    @property
    def path_label(self) -> str:
        return format_path(self.path)

    @property
    def value_label(self) -> str:
        if isinstance(self.value, tuple):
            return "[" + ", ".join(_format_scalar(value) for value in self.value) + "]"
        return _format_scalar(self.value)


def _private_key(key: str) -> bool:
    parts = (key, *re.split(r"[.\[\]/:\s]+", key))
    return any(sensitive_field(part) or normalized_field(part) in _PRIVATE_NAMES for part in parts)


def _scalar(value, hidden: tuple[str, ...]) -> bool:
    if type(value) is bool:
        return scrub_text(_format_scalar(value), hidden) == _format_scalar(value)
    if isinstance(value, str) and (len(value) > 64 or not _NUMERIC_TEXT.fullmatch(value.strip())):
        return False
    return number(value) is not None and scrub_text(str(value).strip(), hidden) == str(value).strip()


def quota_samples(data: dict, sensitive: tuple[str, ...]) -> tuple[QuotaSample, ...]:
    hidden = set(sensitive)
    remaining = MAX_PREVIEW_NODES

    def collect(value, private=False):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise PreviewLimit()
        if isinstance(value, dict):
            for key, child in value.items():
                collect(child, private or _private_key(key))
        elif isinstance(value, list):
            for child in value:
                collect(child, private)
        elif private and type(value) in (int, float, str):
            candidate = str(value).strip()
            if len(candidate) >= 4:
                hidden.add(candidate)

    collect(data)
    secrets = tuple(hidden)
    result = []

    def visit(value, path=()):
        if len(path) > 8:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if (0 < len(key) <= 256 and key.isprintable() and not _private_key(key)
                        and scrub_text(key, secrets) == key):
                    visit(child, (*path, key))
        elif isinstance(value, list):
            if 0 < len(value) <= 64 and all(_scalar(child, secrets) for child in value):
                result.append(QuotaSample(path, tuple(value)))
            for index, child in enumerate(value[:64]):
                visit(child, (*path, index))
        elif _scalar(value, secrets):
            result.append(QuotaSample(path, value))

    visit(data)
    return tuple(result)
