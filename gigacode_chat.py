#!/usr/bin/env python3
"""Простой чат с GigaCode прямо из терминала — для проверки доступа без десктопа и агента.

Делает всё сам: берёт device_code (из ~/.gigacode/device_id), получает токен через
/api/v2/auth/plugin, держит его свежим (токен живёт ~10 минут — обновляем заранее),
читает /api/v2/config (chat.url и модель) и шлёт сообщения в /api/v2/chat/completions.

Получение и обновление токена — в DesktopAuth (gigacode_auth.py). Здесь только диалог.

Запуск (корп-контур):
  python3 gigacode_chat.py \
      --login 24059246@sigma.sbrf.ru \
      --device-code-file ~/.gigacode/device_id \
      --base https://gigacode.sberbank.ru --insecure

Потом просто пиши сообщения и жми Enter. Выход — /quit, пустая строка игнорируется,
/reset очищает историю диалога.
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request

from gigacode_auth import DesktopAuth, CredentialsError

DEFAULT_BASE = "https://gigacode.sberbank.ru"


def _ssl_ctx(insecure: bool):
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return None


def pick_chat_url(config: dict, base: str) -> str:
    chat = (config or {}).get("chat") or {}
    url = chat.get("url")
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return base.rstrip("/") + "/api/v2/chat/completions"


def pick_model(config: dict, override: str = None) -> str:
    if override:
        return override
    chat = (config or {}).get("chat") or {}
    for m in chat.get("models", []):
        if isinstance(m, dict) and m.get("model"):
            return m["model"]
    return "GigaChat"


def send_chat(url: str, token: str, model: str, messages: list, insecure: bool, timeout: float = 120) -> str:
    """Один запрос к chat/completions (без стрима). Возвращает текст ответа ассистента."""
    body = json.dumps({"model": model, "messages": messages, "stream": False}).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "Accept": "application/json", "User-Agent": "gigacode-chat"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx(insecure)) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError("HTTP {}: {}".format(e.code, detail))
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(str(e))
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return "[нет поля choices[0].message.content; сырой ответ] " + json.dumps(data, ensure_ascii=False)[:500]


def main():
    ap = argparse.ArgumentParser(description="Терминальный чат с GigaCode (проверка доступа)")
    ap.add_argument("--base", default=os.environ.get("GIGACODE_BASE", DEFAULT_BASE),
                    help="корень API, напр. https://gigacode.sberbank.ru")
    ap.add_argument("--device-code", help="device_code напрямую")
    ap.add_argument("--device-code-file", default="~/.gigacode/device_id",
                    help="файл с device_code (умолчание ~/.gigacode/device_id)")
    ap.add_argument("--login", default=os.environ.get("GIGACODE_LOGIN"), help="логин (email)")
    ap.add_argument("--plugin-name", default="cli")
    ap.add_argument("--plugin-version", default="26.11.141")
    ap.add_argument("--env-name", default="linux")
    ap.add_argument("--env-version", default="1.0")
    ap.add_argument("--locale", default="ru", choices=["ru", "eng"])
    ap.add_argument("--model", help="имя модели (по умолчанию первая из config)")
    ap.add_argument("--system", help="системное сообщение (role=system) в начало диалога")
    ap.add_argument("--insecure", action="store_true",
                    default=os.environ.get("NODE_TLS_REJECT_UNAUTHORIZED") == "0")
    a = ap.parse_args()

    auth = DesktopAuth(
        creds_file="/nonexistent",  # десктоп не нужен
        config_url=a.base.rstrip("/") + "/api/v2/config",
        auth_url=a.base.rstrip("/") + "/api/v2/auth/plugin",
        self_refresh="auto", insecure=a.insecure,
        device_code=a.device_code, device_code_file=a.device_code_file,
        seed={"login": a.login, "plugin_name": a.plugin_name, "plugin_version": a.plugin_version,
              "env_name": a.env_name, "env_version": a.env_version},
        locale=a.locale, plugin_version=a.plugin_version,
        log=lambda t: print("  ·", t, file=sys.stderr))

    print("Получаю токен…", file=sys.stderr)
    try:
        creds = auth.credentials()       # токен + config
    except CredentialsError as e:
        st = auth.status()
        print("Не удалось получить токен:", e, file=sys.stderr)
        if st.get("needsLogin") and st.get("loginUrl"):
            print("Войди в браузере и повтори запуск:\n  " + st["loginUrl"], file=sys.stderr)
        sys.exit(1)

    auth.start_watcher()                 # дальше токен обновляется сам каждые ~10 минут
    config = creds.get("config") or {}
    chat_url = pick_chat_url(config, a.base)
    model = pick_model(config, a.model)
    st = auth.status()
    print("Готово. Модель: {} | {}".format(model, chat_url), file=sys.stderr)
    print("Пиши сообщение и Enter. Команды: /reset — очистить, /quit — выход.\n", file=sys.stderr)

    messages = []
    if a.system:
        messages.append({"role": "system", "content": a.system})

    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print(); break
        if not line:
            continue
        if line in ("/quit", "/exit", "/q"):
            break
        if line == "/reset":
            messages = ([{"role": "system", "content": a.system}] if a.system else [])
            print("(история очищена)", file=sys.stderr); continue
        messages.append({"role": "user", "content": line})
        try:
            token = auth.credentials()["accessToken"]   # всегда свежий
            reply = send_chat(chat_url, token, model, messages, a.insecure)
        except (CredentialsError, RuntimeError) as e:
            print("Ошибка:", e, file=sys.stderr)
            messages.pop()                               # откатываем неотвеченное сообщение
            continue
        print(reply + "\n")
        messages.append({"role": "assistant", "content": reply})

    auth.stop()
    print("Пока!", file=sys.stderr)


if __name__ == "__main__":
    main()
