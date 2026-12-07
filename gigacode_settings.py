"""Настройки gigacode-serve: умолчания, файл, окружение, флаги — с единым приоритетом.

Приоритет (сильнее → слабее): флаг командной строки → переменная окружения →
файл настроек (~/.gigacode-serve/settings.json) → встроенное умолчание.

Один список SPEC описывает все параметры и используется и для argparse, и для файла,
и для веб-интерфейса, чтобы они не расходились.
"""
from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List, Optional

DEFAULT_SETTINGS_FILE = "~/.gigacode-serve/settings.json"


class Setting:
    __slots__ = ("key", "type", "default", "env", "choices", "secret", "editable", "help")

    def __init__(self, key, type_, default, env=None, choices=None, secret=False,
                 editable=True, help=""):
        self.key = key
        self.type = type_        # "str" | "int" | "float" | "bool" | "list" | "str?"
        self.default = default
        self.env = env
        self.choices = choices
        self.secret = secret      # не отдавать значение в /settings, не показывать в UI
        self.editable = editable  # можно ли менять из веб-интерфейса
        self.help = help


# Порядок = порядок в argparse и в UI
SPEC: List[Setting] = [
    Setting("host", "str", "127.0.0.1", "GIGACODE_HOST", help="адрес; 0.0.0.0 — открыть в сеть (нужен token)"),
    Setting("port", "int", 8765, "GIGACODE_PORT", help="порт"),
    Setting("workdir", "str", "./workspace", "GIGACODE_WORKDIR", help="каталог по умолчанию (агент правит файлы)"),
    Setting("cmd", "str?", None, "GIGACODE_CMD", help="команда запуска CLI (по умолчанию gigacode из PATH)"),
    Setting("approval_mode", "str", "auto-edit", "GIGACODE_APPROVAL_MODE",
            choices=["plan", "default", "auto-edit"], help="режим подтверждений"),
    Setting("api_backend", "str", "acp", "GIGACODE_API_BACKEND", choices=["acp", "cli"],
            help="/api/chat и /v1: acp (живая сессия) или cli (gigacode -p)"),
    Setting("api_permission", "str", "reject", "GIGACODE_API_PERMISSION",
            choices=["ask", "allow", "reject"], help="разрешения в /api/chat и /v1"),
    Setting("timeout", "float", 1800.0, "GIGACODE_TIMEOUT", help="предел одного хода, с"),
    Setting("permission_timeout", "float", 1800.0, "GIGACODE_PERMISSION_TIMEOUT",
            help="ожидание ответа на запрос разрешения, с"),
    Setting("max_sessions", "int", 16, "GIGACODE_MAX_SESSIONS", help="живых сессий одновременно"),
    Setting("max_pending_prompts", "int", 5, "GIGACODE_MAX_PENDING", help="очередь запросов на сессию"),
    Setting("idle_timeout", "float", 1800.0, "GIGACODE_IDLE_TIMEOUT", help="закрывать простаивающие сессии, с"),
    Setting("max_parallel", "int", 2, "GIGACODE_MAX_PARALLEL", help="только для api-backend cli"),
    Setting("token", "str?", None, "GIGACODE_TOKEN", secret=True, editable=True,
            help="Authorization: Bearer <token> для доступа к API (секрет)"),
    # --- managed-режим (токен десктопа) ---
    Setting("desktop_auth", "str", "auto", "GIGACODE_DESKTOP_AUTH", choices=["auto", "on", "off"],
            help="передавать токен десктопа агенту"),
    Setting("creds_file", "str", "~/.gigacode-desktop/gigacode_token.json", "GIGACODE_CREDS_FILE",
            help="файл с JWT-токеном десктопа"),
    Setting("config_url", "str?", None, "GIGACODE_CONFIG_URL",
            help="config-эндпоинт (пусто — определить из токена/бинаря)"),
    Setting("config_file", "str?", None, "GIGACODE_CONFIG_FILE", help="готовая конфигурация бэкенда (json)"),
    Setting("plugin_version", "str?", None, "GIGACODE_PLUGIN_VERSION", help="pluginVersion, напр. 26.11.164"),
    Setting("self_refresh", "str", "auto", "GIGACODE_SELF_REFRESH", choices=["off", "auto"],
            help="auto — сервер сам обновляет токен по device_code"),
    Setting("auth_url", "str?", None, "GIGACODE_AUTH_URL", help="эндпоинт обновления токена"),
    # --- старт self-refresh прямо от device_code (без десктопа) ---
    Setting("device_code", "str?", None, "GIGACODE_DEVICE_CODE", secret=True, editable=True,
            help="device_code напрямую (секрет; иначе берётся из device_code_file)"),
    Setting("device_code_file", "str", "~/.gigacode/device_id", "GIGACODE_DEVICE_CODE_FILE",
            help="файл с device_code (целевой путь без десктопа)"),
    Setting("login", "str?", None, "GIGACODE_LOGIN", help="логин (email) для запроса токена"),
    Setting("plugin_name", "str", "cli", "GIGACODE_PLUGIN_NAME", help="имя клиента (как ide= в ссылке входа)"),
    Setting("env_name", "str", "linux", "GIGACODE_ENV_NAME", help="окружение: linux | mac | win"),
    Setting("env_version", "str", "1.0", "GIGACODE_ENV_VERSION", help="версия ОС (непустая — config требует claim)"),
    Setting("locale", "str", "ru", "GIGACODE_LOCALE", choices=["ru", "eng"], help="locale в запросе токена"),
    Setting("auth_header", "list", [], None, secret=True, editable=False,
            help="доп. заголовки входа 'Имя: значение' (секрет)"),
    Setting("insecure", "bool", False, "GIGACODE_INSECURE", help="не проверять TLS-сертификат бэкенда"),
    Setting("token_refresh_buffer", "float", 120.0, "GIGACODE_TOKEN_REFRESH_BUFFER",
            help="обновлять токен за N секунд до истечения"),
]
BY_KEY = {s.key: s for s in SPEC}


class SettingsError(Exception):
    pass


def _coerce(s: Setting, value: Any) -> Any:
    if value is None:
        return None
    try:
        if s.type == "int":
            return int(value)
        if s.type == "float":
            return float(value)
        if s.type == "bool":
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ("1", "true", "yes", "on", "да")
        if s.type == "list":
            if isinstance(value, list):
                return [str(x) for x in value]
            return [x for x in str(value).split("\n") if x.strip()]
        return str(value)  # str, str?
    except (ValueError, TypeError):
        raise SettingsError("{}: ожидалось {}, получено {!r}".format(s.key, s.type, value))


def _validate(s: Setting, value: Any):
    if s.choices and value is not None and value not in s.choices:
        raise SettingsError("{}: допустимо {}, получено {!r}".format(s.key, "/".join(s.choices), value))


def load_file(path: str) -> Dict[str, Any]:
    """Читает файл настроек. Нет файла — {}. Неизвестные ключи игнорируются."""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SettingsError("Не прочитать файл настроек {}: {}".format(path, e))
    if not isinstance(data, dict):
        raise SettingsError("Файл настроек должен быть JSON-объектом: {}".format(path))
    return {k: v for k, v in data.items() if k in BY_KEY}


def save_file(path: str, data: Dict[str, Any]):
    """Пишет файл настроек (создавая каталог). Хранит только известные ключи."""
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    clean = {}
    for k, v in data.items():
        s = BY_KEY.get(k)
        if not s:
            continue
        v = _coerce(s, v)
        _validate(s, v)
        clean[k] = v
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=os.path.dirname(path) or ".", delete=False
    ) as f:
        try:
            json.dump(clean, f, ensure_ascii=False, indent=2)
            f.close()
            os.replace(f.name, path)
        finally:
            try:
                os.unlink(f.name)
            except FileNotFoundError:
                pass
    return clean


def resolve(cli_explicit: Dict[str, Any], file_data: Dict[str, Any]) -> Dict[str, Any]:
    """Итоговые настройки: флаг → env → файл → умолчание. Значения приведены к типу и проверены."""
    out: Dict[str, Any] = {}
    for s in SPEC:
        if s.key in cli_explicit:
            val = cli_explicit[s.key]
        elif s.env and os.environ.get(s.env) is not None:
            val = os.environ[s.env]
        elif s.key in file_data:
            val = file_data[s.key]
        else:
            val = s.default
        val = _coerce(s, val)
        _validate(s, val)
        out[s.key] = val
    return out


def effective_sources(cli_explicit: Dict[str, Any], file_data: Dict[str, Any]) -> Dict[str, str]:
    """Откуда взято каждое значение (cli/env/file/default) — для показа в UI."""
    src = {}
    for s in SPEC:
        if s.key in cli_explicit:
            src[s.key] = "cli"
        elif s.env and os.environ.get(s.env) is not None:
            src[s.key] = "env"
        elif s.key in file_data:
            src[s.key] = "file"
        else:
            src[s.key] = "default"
    return src


def public_view(values: Dict[str, Any], sources: Dict[str, str]) -> List[dict]:
    """Список настроек для веб-интерфейса: секреты скрыты, значения не-секретов видны."""
    rows = []
    for s in SPEC:
        row = {"key": s.key, "type": s.type, "choices": s.choices, "secret": s.secret,
               "editable": s.editable, "help": s.help, "source": sources.get(s.key, "default")}
        if s.secret:
            v = values.get(s.key)
            row["set"] = bool(v)  # для секретов — только факт наличия
        else:
            row["value"] = values.get(s.key)
        rows.append(row)
    return rows
