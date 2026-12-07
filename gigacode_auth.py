"""Учётные данные для `gigacode --acp` в managed-режиме (gigacode 26.11+).

С версии 26.11 запуск `gigacode --acp` не входит в учётку сам: он ждёт, что токен и
конфигурацию бэкенда ему передаст клиент — так делает десктоп. Этот модуль повторяет
поведение десктопа для gigacode-serve:

  * читает JWT-токен из файла десктопа (~/.gigacode-desktop/gigacode_token.json);
  * знает срок жизни токена (из файла или из полей `exp`/`expiryDate`); токен живёт ~10 минут;
  * получает конфигурацию бэкенда (chat.url, модели, features) с config-эндпоинта;
  * раздаёт сессиям {accessToken, config, pluginVersion} и обновляет их, когда токен меняется;
  * умеет САМ обновлять токен (self-refresh): POST на /auth/plugin с тем же `device_code`,
    который зашит в текущем JWT. После одного согласия в браузере бэкенд отдаёт свежий
    токен по тому же device_code без повторного входа. Это убирает необходимость держать
    десктоп включённым. Режим включается флагом и является «лучшей попыткой»: если бэкенд
    всё же требует согласие в браузере, модуль откатывается на чтение файла десктопа.

Токен и device_code — секреты. Модуль НИКОГДА не кладёт их в события/логи: наружу идут
только длины, срок действия и признак наличия.
"""
from __future__ import annotations

import base64
import glob
import json
import os
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, List, Optional

DEFAULT_CREDS_FILE = "~/.gigacode-desktop/gigacode_token.json"
DEFAULT_CONFIG_URL = "https://gigacode.ru/api/v2/config"


def discover_config_url(base_command: Optional[List[str]]) -> Optional[str]:
    """Находит config-эндпоинт из `configUrl.txt` рядом с бинарём gigacode.

    У корпоративной сборки там лежит корпоративный URL (напр. gigacode.sberbank.ru),
    так что `--config-url` передавать не нужно. Возвращает URL или None.
    """
    if not base_command:
        return None
    exe = shutil.which(base_command[0]) or base_command[0]
    cands = []
    # шим ~/.local/bin/gigacode -> ~/.local/opt/gigacode-cli/<ver>/bin/configUrl.txt
    try:
        with open(exe, encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
        if "GIGACODE_CLI_ROOT=" in head:
            root = head.split("GIGACODE_CLI_ROOT='")[1].split("'")[0]
            ver = open(os.path.join(root, "current-version.txt")).read().strip()
            cands.append(os.path.join(root, ver, "bin", "configUrl.txt"))
    except (OSError, IndexError):
        pass
    try:
        real = os.path.realpath(exe)
    except OSError:
        real = exe
    d = os.path.dirname(real)
    for _ in range(4):
        cands += [os.path.join(d, "configUrl.txt"), os.path.join(d, "bin", "configUrl.txt")]
        d = os.path.dirname(d)
    cands += glob.glob(os.path.expanduser("~/.local/opt/gigacode-cli/*/bin/configUrl.txt"))
    for c in dict.fromkeys(cands):
        try:
            url = open(c, encoding="utf-8").read().strip()
        except OSError:
            continue
        if url.startswith("https://"):
            return url
    return None
# запас перед истечением: обновляем токен за это число секунд до `expiresAt`
DEFAULT_REFRESH_BUFFER = 120
DEFAULT_POLL = 60


class CredentialsError(Exception):
    """Нет пригодного токена — осмысленный текст для показа пользователю."""


def _b64url_json(segment: str) -> Optional[dict]:
    try:
        pad = "=" * (-len(segment) % 4)
        return json.loads(base64.urlsafe_b64decode(segment + pad).decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def decode_jwt_payload(token: str) -> dict:
    """Полезная нагрузка JWT без проверки подписи (нам нужны только claims: exp, device_code…)."""
    parts = token.split(".")
    if len(parts) >= 2:
        return _b64url_json(parts[1]) or {}
    return {}


def _as_unix_seconds(value) -> Optional[float]:
    """Приводит exp/expiryDate (секунды или миллисекунды) к unix-секундам."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return value / 1000.0 if value > 1e11 else float(value)


class DesktopAuth:
    """Источник учётных данных, общий для всех сессий. Потокобезопасен."""

    def __init__(self, *, creds_file: str = DEFAULT_CREDS_FILE, config_url: Optional[str] = None,
                 config_file: Optional[str] = None, plugin_version: Optional[str] = None,
                 self_refresh: str = "off", auth_url: Optional[str] = None,
                 auth_headers: Optional[dict] = None, insecure: bool = False,
                 refresh_buffer: float = DEFAULT_REFRESH_BUFFER, poll: float = DEFAULT_POLL,
                 on_refresh: Optional[Callable[[dict], None]] = None,
                 base_command: Optional[List[str]] = None,
                 device_code: Optional[str] = None, device_code_file: Optional[str] = None,
                 seed: Optional[dict] = None, locale: str = "ru",
                 log: Optional[Callable[[str], None]] = None):
        self.creds_file = os.path.expanduser(creds_file)
        # config-url определяется лениво (нужен токен для iss); явный аргумент имеет приоритет
        self.config_url = config_url
        self._base_command = base_command
        self.config_file = os.path.expanduser(config_file) if config_file else None
        self.plugin_version = plugin_version
        self.self_refresh = self_refresh  # off | auto
        self.auth_url = auth_url
        self.auth_headers = auth_headers or {}
        self.insecure = insecure
        self.refresh_buffer = refresh_buffer
        self.poll = poll
        self.on_refresh = on_refresh
        self.locale = locale
        # «затравка» для self-refresh без токена десктопа: поля тела /auth/plugin,
        # которые иначе берутся из payload готового JWT (login, env_name и т.п.)
        self.seed = {k: v for k, v in (seed or {}).items() if v}
        self._log = log or (lambda _t: None)

        self._lock = threading.RLock()
        self._token: Optional[str] = None
        self._expires_at: Optional[float] = None  # unix-секунды
        # device_code можно задать напрямую (из флага или файла CLI ~/.gigacode/device_id),
        # тогда десктоп и его токен не нужны вовсе
        self._device_code: Optional[str] = device_code or self._read_device_code_file(device_code_file)
        self._payload: dict = {}
        self._config: Optional[dict] = None
        self._config_url_resolved: Optional[str] = None
        self._file_mtime: Optional[float] = None
        self._source: str = "none"       # file | self_refresh | none
        self._last_error: Optional[str] = None
        self._last_refresh_ms: Optional[int] = None
        self._refresh_error: Optional[str] = None  # почему не удалось обновить по device_code
        self._needs_login = False                  # бэкенд ждёт подтверждения входа в браузере
        self._stop = threading.Event()
        self._watcher: Optional[threading.Thread] = None

    @staticmethod
    def _read_device_code_file(path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        try:
            code = open(os.path.expanduser(path), encoding="utf-8").read().strip()
        except OSError:
            return None
        return code or None

    # --- публичное --------------------------------------------------------
    def start_watcher(self):
        if self._watcher is None:
            self._watcher = threading.Thread(target=self._watch_loop, name="gc-auth-watch", daemon=True)
            self._watcher.start()

    def stop(self):
        self._stop.set()

    def credentials(self) -> dict:
        """{accessToken, config, pluginVersion}. Обновляет при необходимости. Бросает CredentialsError."""
        with self._lock:
            if not self._token or self._needs_refresh():
                self._ensure_fresh()
            if not self._token:
                raise CredentialsError(self._last_error or "Токен недоступен")
            if self._config is None:
                self._config = self._load_config()
            creds = {"accessToken": self._token, "config": self._config}
            pv = self.plugin_version or self._payload.get("plugin_version")
            if pv:
                creds["pluginVersion"] = pv
            return creds

    def status(self) -> dict:
        """Безопасная для показа сводка: без самого токена и device_code."""
        with self._lock:
            now = time.time()
            left = int(self._expires_at - now) if self._expires_at is not None else None
            return {
                "tokenPresent": bool(self._token),
                "source": self._source,
                "expiresAt": int(self._expires_at * 1000) if self._expires_at is not None else None,
                "secondsLeft": left,
                "expired": left is not None and left <= 0,
                "expiringSoon": left is not None and 0 < left <= self.refresh_buffer,
                "selfRefresh": self.self_refresh,
                "deviceCodePresent": bool(self._device_code),
                "configLoaded": self._config is not None,
                "configUrl": (self._config_url_resolved or self.config_url
                              or (self._resolve_config_url() if self._token else None)),
                "models": self._config_models(),
                "login": self._payload.get("login"),
                "scope": self._payload.get("scope"),
                "credsFile": self.creds_file,
                "lastRefreshAt": self._last_refresh_ms,
                "lastError": self._last_error,
                "refreshError": self._refresh_error,
                "needsLogin": self._needs_login,
                # ссылка нужна пользователю, чтобы подтвердить вход; показываем только когда она нужна
                "loginUrl": self.login_url() if self._needs_login else None,
            }

    def login_url(self) -> Optional[str]:
        """Страница подтверждения входа для текущего device_code (как открывает десктоп)."""
        if not self._device_code:
            return None
        base = self._api_base()
        p = self._payload
        ide = "{}/{}".format(p.get("plugin_name", "gigacode-desktop"), p.get("env_name", "linux"))
        return "{}/connect?code={}&ide={}".format(base, self._device_code,
                                                  urllib.parse.quote(ide, safe=""))

    def chat_url(self) -> str:
        """URL чат-эндпоинта из конфигурации (для прямого прокси). Под _lock не нужен — читаем снимок."""
        with self._lock:
            cfg = self._config or {}
            url = (cfg.get("chat") or {}).get("url")
            if isinstance(url, str) and url.startswith("https://"):
                return url
            return self._api_base() + "/api/v2/chat/completions"

    def ssl_context(self):
        """SSL-контекст (учитывает insecure) — для прямых запросов из прокси."""
        return self._ssl_ctx()

    def force_refresh(self) -> dict:
        with self._lock:
            self._expires_at = 0  # заставить обновиться
            self._ensure_fresh()
            return self.status()

    def preload(self):
        """Подтянуть токен и конфигурацию на старте, чтобы ошибки всплыли сразу, а не на первой сессии."""
        with self._lock:
            try:
                self._ensure_fresh()
                if self._token and self._config is None:
                    self._config = self._load_config()
            except CredentialsError as e:
                self._last_error = str(e)

    # --- внутреннее: срок и обновление ------------------------------------
    def _needs_refresh(self) -> bool:
        if self._expires_at is None:
            return False  # срок неизвестен — считаем токен годным, обновимся по 401/требованию агента
        return time.time() >= self._expires_at - self.refresh_buffer

    def _is_expired(self) -> bool:
        return self._expires_at is not None and time.time() >= self._expires_at

    def _ensure_fresh(self):
        """Привести токен в годное состояние: файл → self-refresh → понятная ошибка. Под _lock."""
        prev = self._token
        # 1. Файл десктопа (desktop мог только что обновить токен)
        if self._load_from_file() and not self._needs_refresh():
            self._refresh_error = None
            self._needs_login = False
            self._after_change(prev, "file")
            return
        # 2. Сам обновляем по device_code
        if self.self_refresh == "auto" and self._device_code:
            try:
                self._do_self_refresh()
                self._refresh_error = None
                self._needs_login = False
                self._after_change(prev, "self_refresh")
                return
            except CredentialsError as e:
                self._refresh_error = str(e)
                self._last_error = str(e)
                self._log("self-refresh не удался: {}".format(e))
                if self._needs_login:
                    self._log("нужен вход в браузере: {}".format(self.login_url() or "?"))
        # 3. Токен ещё не истёк (просто близко к сроку) — отдаём его. Истёкший не отдаём:
        #    бэкенд всё равно ответит 401, а настоящая причина (почему не обновился) потеряется.
        if self._token and not self._is_expired():
            self._log("отдаю токен, срок которого на исходе: обновить не удалось")
            self._after_change(prev, self._source if self._source != "none" else "file")
            return
        if self._token:
            reason = self._refresh_error or (
                "self-refresh выключен" if self.self_refresh != "auto" else "нет device_code")
            raise CredentialsError("Токен в {} истёк, а обновить его не удалось: {}. {}".format(
                self.creds_file, reason,
                "Войдите по ссылке: {}".format(self.login_url()) if self._needs_login and self.login_url()
                else "Откройте десктоп GigaCode или нажмите «Обновить токен» позже."))
        raise CredentialsError(self._last_error or self._no_token_hint())

    def _after_change(self, prev_token: Optional[str], source: str):
        self._source = source
        if self._token and self._token != prev_token:
            self._config = None  # новый токен — перечитать конфигурацию под него
            self._last_refresh_ms = int(time.time() * 1000)
            self._last_error = None
        if self._token and self._config is None:
            try:
                self._config = self._load_config()
            except CredentialsError as e:
                self._last_error = str(e)
        if self._token and self._token != prev_token:
            if self.on_refresh:
                try:
                    self.on_refresh(self._current_creds_unlocked())
                except Exception as e:  # noqa: BLE001
                    self._log("on_refresh callback error: {!r}".format(e))

    def _current_creds_unlocked(self) -> dict:
        creds = {"accessToken": self._token, "config": self._config}
        pv = self.plugin_version or self._payload.get("plugin_version")
        if pv:
            creds["pluginVersion"] = pv
        return creds

    def _no_token_hint(self) -> str:
        if not os.path.exists(self.creds_file):
            return ("Файл токена не найден: {}. Откройте десктоп GigaCode и войдите — "
                    "он создаст токен.".format(self.creds_file))
        return ("В {} нет пригодного токена. Откройте десктоп GigaCode, чтобы он обновил "
                "токен.".format(self.creds_file))

    # --- внутреннее: файл -------------------------------------------------
    def _load_from_file(self) -> bool:
        """Читает токен из файла десктопа. True — токен загружен (возможно, протухший)."""
        try:
            st = os.stat(self.creds_file)
        except OSError:
            return False
        if self._file_mtime == st.st_mtime and self._token:
            return True  # файл не менялся — не перечитываем
        try:
            with open(self.creds_file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            self._last_error = "Не прочитать {}: {}".format(self.creds_file, e)
            return False
        token = self._pick_token(data)
        if not token:
            self._last_error = "В {} не найден токен".format(self.creds_file)
            return False
        self._file_mtime = st.st_mtime
        self._set_token(token, file_expiry=self._pick_expiry(data))
        return True

    @staticmethod
    def _pick_token(data) -> Optional[str]:
        if isinstance(data, dict):
            for path in ("token", "accessToken", "access_token", "auth.accessToken",
                         "auth.access_token", "auth.token", "credentials.accessToken"):
                cur = data
                for part in path.split("."):
                    cur = cur.get(part) if isinstance(cur, dict) else None
                if isinstance(cur, str) and len(cur) > 16:
                    return cur
        return None

    @staticmethod
    def _pick_expiry(data):
        if isinstance(data, dict):
            for k in ("expiryDate", "expiresAt", "expires_at", "expiry"):
                v = _as_unix_seconds(data.get(k))
                if v:
                    return v
        return None

    def _set_token(self, token: str, *, file_expiry=None, expires_in=None):
        self._token = token
        self._payload = decode_jwt_payload(token)
        dc = self._payload.get("device_code")
        if isinstance(dc, str) and dc:
            self._device_code = dc
        exp = file_expiry
        if exp is None and expires_in:
            exp = time.time() + float(expires_in)
        if exp is None:
            exp = _as_unix_seconds(self._payload.get("exp"))
        self._expires_at = exp

    # --- внутреннее: конфигурация бэкенда ---------------------------------
    def _resolve_config_url(self) -> str:
        """config-эндпоинт: явный аргумент → iss из токена → configUrl.txt рядом с бинарём → публичный.

        iss надёжнее всего: это издатель именно нашего токена (у Сбера — gigacode.sberbank.ru).
        """
        if self.config_url:
            return self.config_url
        if self._config_url_resolved:
            return self._config_url_resolved
        iss = self._payload.get("iss")
        if isinstance(iss, str) and iss.startswith("https://"):
            resolved = iss.rstrip("/") + "/api/v2/config"
        elif self.auth_url and self.auth_url.startswith("https://"):
            # токена ещё нет (iss неизвестен), но дали явный auth-url — берём его хост
            base = self.auth_url.split("/api/v2/auth/plugin")[0].rstrip("/")
            resolved = base + "/api/v2/config"
        else:
            resolved = discover_config_url(self._base_command) or DEFAULT_CONFIG_URL
        self._config_url_resolved = resolved
        return resolved

    def _load_config(self) -> dict:
        if self.config_file:
            try:
                with open(self.config_file, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError) as e:
                raise CredentialsError("Не прочитать config {}: {}".format(self.config_file, e))
        return self._fetch_config(self._resolve_config_url())

    def _fetch_config(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + (self._token or ""), "Accept": "application/json",
            "User-Agent": "gigacode-serve"})
        try:
            with urllib.request.urlopen(req, timeout=30, context=self._ssl_ctx()) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise CredentialsError("config {}: HTTP {}".format(url, e.code))
        except Exception as e:  # noqa: BLE001
            raise CredentialsError("config {}: {}".format(url, e))
        if isinstance(data, dict) and ("chat" in data or "infra" in data):
            return data
        if isinstance(data, dict):
            for k in ("config", "data", "result"):
                inner = data.get(k)
                if isinstance(inner, dict) and ("chat" in inner or "infra" in inner):
                    return inner
        raise CredentialsError("config {}: ответ не похож на конфигурацию (нет chat/infra)".format(url))

    def _config_models(self):
        if not isinstance(self._config, dict):
            return None
        chat = self._config.get("chat") or {}
        return [m.get("model") for m in chat.get("models", []) if isinstance(m, dict)] or None

    # --- внутреннее: self-refresh -----------------------------------------
    def _api_base(self) -> str:
        """https://host — корень бэкенда, выведенный из config-url."""
        base = self._resolve_config_url()
        for suffix in ("/api/v2/config", "/config"):
            if base.endswith(suffix):
                return base[: -len(suffix)]
        return base.rstrip("/")

    def _auth_endpoint(self) -> str:
        if self.auth_url:
            return self.auth_url
        return self._api_base() + "/api/v2/auth/plugin"

    def _do_self_refresh(self):
        """POST device_code на /auth/plugin → свежий JWT. Бросает CredentialsError при неудаче."""
        if not self._device_code:
            raise CredentialsError("нет device_code для обновления")
        p = self._payload
        s = self.seed
        # Сервер вписывает эти поля в JWT, а /config потом ТРЕБУЕТ их наличия
        # (env_name, env_version, plugin_name, plugin_version). Пустые строки сервер
        # отбрасывает → токен без claim → config даёт 400. Поэтому все четыре непустые.
        # приоритет: явная «затравка» → claims текущего JWT → непустое умолчание
        body = json.dumps({
            "device_code": self._device_code,
            "env_name": s.get("env_name") or p.get("env_name") or "linux",
            "env_version": s.get("env_version") or p.get("env_version") or "1.0",
            # имя клиента — как в ссылке входа (ide=cli/<os>): именно "cli", не "gigacode-cli".
            # Если токен пришёл из файла десктопа — берём его plugin_name как есть.
            "plugin_name": s.get("plugin_name") or p.get("plugin_name") or "cli",
            "plugin_version": (self.plugin_version or s.get("plugin_version")
                               or p.get("plugin_version") or "26.11.141"),
            "login": s.get("login") or p.get("login", "unknown-user"),
            "locale": self.locale,
        }).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "gigacode-serve"}
        headers.update(self.auth_headers)
        url = self._auth_endpoint()
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30, context=self._ssl_ctx()) as r:
                payload = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            err = self._error_code(e)
            # authorization_pending / 401 / 403 — бэкенд ждёт подтверждения входа в браузере
            low = (err or "").lower()
            self._needs_login = "authorization_pending" in low or "slow_down" in low \
                or e.code in (401, 403) or (e.code == 400 and (not low or "invalid_grant" in low
                                                                or "access_denied" in low))
            raise CredentialsError("auth/plugin {}: HTTP {}{}{}".format(
                url, e.code, " ({})".format(err) if err else "",
                " — нужен вход в браузере" if self._needs_login else ""))
        except Exception as e:  # noqa: BLE001
            raise CredentialsError("auth/plugin {}: {}".format(url, e))
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            err = payload.get("error") if isinstance(payload, dict) else None
            self._needs_login = err in ("authorization_pending", "slow_down")
            raise CredentialsError("auth/plugin: в ответе нет access_token{}".format(
                " ({})".format(err) if err else ""))
        self._set_token(token, expires_in=payload.get("expires_in"))
        self._config = None  # перечитаем конфигурацию под новый токен
        self._log("self-refresh: получен новый токен (живёт ~{}с)".format(payload.get("expires_in")))

    @staticmethod
    def _error_code(e: urllib.error.HTTPError) -> Optional[str]:
        """Поле `error` из JSON-тела ошибки (OAuth-стиль). Тело в логи целиком не кладём."""
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return None
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            # не JSON — покажем начало текста ответа (без переводов строк), это подсказка от бэкенда
            text = " ".join(raw.split())[:160]
            return text or None
        if isinstance(data, dict):
            parts = []
            for k in ("error", "code", "status", "error_description", "message", "detail"):
                v = data.get(k)
                if isinstance(v, (str, int)) and str(v) not in parts:
                    parts.append(str(v)[:120])
            if parts:
                return "; ".join(parts)[:200]
            if data:
                return "поля ответа: " + ", ".join(sorted(data)[:10])
        return None

    def _ssl_ctx(self):
        if self.insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        return None

    # --- фоновый наблюдатель ----------------------------------------------
    def _watch_loop(self):
        # просыпаемся не реже буфера, иначе можем не успеть обновить токен до истечения
        interval = max(2.0, min(self.poll, self.refresh_buffer))
        # пока ждём подтверждения входа в браузере — опрашиваем чаще, как десктоп
        while not self._stop.wait(min(interval, 5.0) if self._needs_login else interval):
            try:
                with self._lock:
                    has = bool(self._token)
                    due = self._needs_refresh()
                    file_changed = self._file_changed()
                    if not has or due or file_changed:
                        self._ensure_fresh()
            except CredentialsError as e:
                with self._lock:
                    self._last_error = str(e)
            except Exception as e:  # noqa: BLE001
                self._log("watcher error: {!r}".format(e))

    def _file_changed(self) -> bool:
        try:
            return os.stat(self.creds_file).st_mtime != self._file_mtime
        except OSError:
            return False


def _main():
    """Проверка без сервера: `python3 gigacode_auth.py [--insecure] [--config-url URL]`.

    Печатает состояние токена и результат обновления по device_code. Секреты не печатает
    (кроме ссылки входа — она нужна, чтобы подтвердить вход в браузере).
    """
    import argparse
    ap = argparse.ArgumentParser(description="Проверка токена GigaCode и самообновления")
    ap.add_argument("--creds-file", default=DEFAULT_CREDS_FILE)
    ap.add_argument("--config-url")
    ap.add_argument("--auth-url", help="полный URL /api/v2/auth/plugin (если config-url не задан)")
    # старт прямо от device_code — десктоп и его токен не нужны
    ap.add_argument("--device-code", help="device_code напрямую (иначе берётся из токена десктопа)")
    ap.add_argument("--device-code-file", help="файл с device_code, напр. ~/.gigacode/device_id")
    ap.add_argument("--login", help="логин (email), для тела запроса")
    ap.add_argument("--plugin-name", help="напр. gigacode-desktop или gigacode-cli")
    ap.add_argument("--plugin-version")
    ap.add_argument("--env-name", help="linux | mac | win")
    ap.add_argument("--env-version", help="версия ОС (должна быть непустой — config требует claim)")
    ap.add_argument("--locale", default="ru")
    ap.add_argument("--insecure", action="store_true",
                    default=os.environ.get("NODE_TLS_REJECT_UNAUTHORIZED") == "0")
    ap.add_argument("--wait-login", type=int, default=0, metavar="SEC",
                    help="если нужен вход в браузере — ждать подтверждения столько секунд")
    a = ap.parse_args()
    seed = {"login": a.login, "plugin_name": a.plugin_name,
            "plugin_version": a.plugin_version, "env_name": a.env_name,
            "env_version": a.env_version}
    auth = DesktopAuth(creds_file=a.creds_file, config_url=a.config_url, auth_url=a.auth_url,
                       self_refresh="auto", insecure=a.insecure,
                       device_code=a.device_code, device_code_file=a.device_code_file,
                       seed=seed, locale=a.locale,
                       plugin_version=a.plugin_version,
                       log=lambda t: print("  [auth]", t, flush=True))
    with auth._lock:
        if not auth._device_code:          # без явного device_code — пробуем файл десктопа
            auth._load_from_file()
        auth._expires_at = 0  # всегда пробуем обновиться, чтобы проверить device_code
    try:
        auth.credentials()
    except CredentialsError as e:
        print("ОШИБКА:", e)
    deadline = time.time() + a.wait_login
    while auth.status()["needsLogin"] and time.time() < deadline:
        time.sleep(5)
        try:
            auth.force_refresh()
        except CredentialsError:
            pass
    st = auth.status()
    for k in ("tokenPresent", "source", "secondsLeft", "deviceCodePresent", "configUrl", "configLoaded",
              "models", "login", "refreshError", "needsLogin", "loginUrl", "lastError"):
        print("{:18} {}".format(k, st.get(k)))
    print("ИТОГ:", "РАБОТАЕТ — токен обновлён без десктопа" if st["source"] == "self_refresh"
          and st["configLoaded"] else "НЕ РАБОТАЕТ")


if __name__ == "__main__":
    _main()
