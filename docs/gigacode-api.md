# GigaCode: авторизация и API — как это устроено

Справочник по тому, что мы установили, разбирая работу десктопа и CLI и наблюдая
сетевые запросы при входе. Всё здесь — наблюдаемое снаружи поведение (эндпоинты,
стандартный OIDC/device-code поток). Внутренняя подпись клиента (чем сервер
отличает «официальный» клиент от чужого) сюда не входит — её мы не разбирали.

---

## 1. Два контура

Поведение одинаковое, различаются только хосты и каталог моделей.

| | Публичный | Корпоративный |
|---|---|---|
| Базовый хост API | `https://gigacode.ru` | `https://gigacode.sberbank.ru` |
| Config | `https://gigacode.ru/api/v2/config` | `https://gigacode.sberbank.ru/api/v2/config` |
| Вход (OIDC) | свой провайдер gitverse | `https://auth-dbz.delta.sbrf.ru` (Keycloak, realm `sigma`) |
| Страница подтверждения | `gitverse.ru/services/gigacode/add-account` | `gigacode.sberbank.ru/connect` |
| Какой хост брать | из `iss` в JWT, либо `configUrl.txt` рядом с бинарём | то же |

Правильный способ узнать контур — **прочитать `iss` из самого токена** (поле JWT),
а не угадывать. У корпоративного токена `iss = https://gigacode.sberbank.ru`.

---

## 2. Поток входа (device-code / OIDC Authorization Code + PKCE)

Это то, что происходит в браузере при входе. Токен в браузер **не возвращается** —
браузер только привязывает `device_code` к учётке.

```
1. Клиент генерирует device_code (случайные 64 hex) и кладёт в ~/.gigacode/device_id
   (у CLI) или в свой конфиг (у десктопа).

2. Клиент открывает в браузере страницу подтверждения:
   КОРП:  https://gigacode.sberbank.ru/connect?code=<device_code>&ide=gigacode-desktop%2Flinux
   CLI:   https://gitverse.ru/services/gigacode/add-account?code=<device_code>&ide=cli%2Fmac
   (ide = <имя клиента>/<ОС>)

3. /connect редиректит (302) на OIDC-провайдера с PKCE:
   Location: https://auth-dbz.delta.sbrf.ru/auth/realms/sigma/protocol/openid-connect/auth
     ?client_id=CI02950177
     &redirect_uri=https%3A%2F%2Fgigacode.sberbank.ru%2Foidc%2Fcallback
     &response_type=code
     &scope=openid+basic+extended
     &state=<...>
     &nonce=<...>
     &code_challenge=<...>&code_challenge_method=S256
   (state / nonce / code_verifier кладутся в куки на Path=/oidc/callback)

4. Пользователь логинится (Сбер ID). Провайдер редиректит (302) на:
   https://gigacode.sberbank.ru/oidc/callback?state=<...>&code=<oidc_code>&session_state=<...>&iss=<...>

5. /oidc/callback меняет oidc_code на сессию, затем 302 обратно на
   /connect?code=<device_code>..., который теперь показывает /connect/success.
   С этого момента device_code на сервере ПОДТВЕРЖДЁН и привязан к учётке.
```

После шага 5 токен получает **программа** (не браузер) — см. следующий раздел.

---

## 3. Получение / обновление токена

```
POST {base}/api/v2/auth/plugin
Content-Type: application/json

{
  "device_code":     "<тот самый код>",
  "env_name":        "linux",            // ОС
  "env_version":     "...",
  "plugin_name":     "gigacode-desktop", // имя клиента
  "plugin_version":  "26.11.141",
  "login":           "<user>@sigma.sbrf.ru"
}
```

Ответ (при успехе):
```json
{ "access_token": "<JWT RS256>", "token_type": "Bearer", "expires_in": 600 }
```

- Токен — **JWT**, живёт **~600 c (10 минут)**.
- После подтверждения входа официальный клиент получает по этому `device_code`
  свежий токен **без браузера**, и так обновляет его каждые ~10 минут.
- ⚠️ На наши запросы сюда сервер отвечает **401** даже после подтверждённого входа.
  Значит, сервер требует от клиента что-то ещё (подпись/attestation официальной
  сборки). Это проверка клиента, а не наш баг. Обходить её нельзя; для своего
  клиента нужен официальный путь (сервисный токен / API-ключ от команды GigaCode).

### Полезная нагрузка JWT (claims)
```
device_code, iss, login, scope [chat, jarvis.model, jarvis.logger],
plugin_name, plugin_version, env_name, env_version, exp
```
`iss` — откуда брать config и auth-эндпоинты. `exp` — срок (unix-секунды).

---

## 4. Конфигурация бэкенда

```
GET {base}/api/v2/config
Authorization: Bearer <access_token>
```
Отдаёт `chat.url`, список моделей (`chat.models[].model`), features.
Нужен рабочий токен; с протухшим — **401** (именно это ловил наш serve).

Из этого каталога клиент берёт имена моделей. Если в настройках клиента указана
модель, которой нет в каталоге, CLI падает:
`fastModel is not present in the current backend catalogue`.

---

## 5. Чат (OpenAI-совместимый)

```
POST {chat.url}            # обычно {base}/api/v2/chat/completions
Authorization: Bearer <access_token>
Content-Type: application/json

{ "model": "<из каталога>", "messages": [ {"role":"user","content":"..."} ], "stream": true }
```
Формат запроса/ответа — как у OpenAI Chat Completions (есть и `responses`-вариант).

---

## 6. Где клиенты хранят состояние

| Клиент | device_code | токен |
|---|---|---|
| Десктоп | свой конфиг | `~/.gigacode-desktop/gigacode_token.json` — **открытый JSON** (`token`, `expiryDate`) |
| CLI 26.11 | `~/.gigacode/device_id` (64 hex) | `~/.gigacode/.protected-storage/api-token-v1.{key,bin}` — **зашифровано** |

Десктопный файл serve читает напрямую. Файл CLI зашифрован, из него токен не
достать — это и правильно.

---

## 7. Три способа работы serve (от простого к «правильному»)

1. **Читать токен из файла десктопа** (`~/.gigacode-desktop/gigacode_token.json`).
   Работает. Минус — нужен запущенный десктоп (можно свёрнутый, в автозапуске).

2. **Запускать CLI как ACP-агента** (`gigacode --acp`). CLI сам официальный клиент:
   сам логинится, сам держит токен свежим, сам отдаёт его агенту. Десктоп не нужен.
   Для корп-контура нужна корпоративная сборка CLI. **Рекомендуемый путь.**

3. **Свой клиент ходит в API напрямую** (`/auth/plugin` → `/config` → `/chat/completions`).
   Для этого serve должен быть официальным клиентом — то есть нужен выданный
   командой GigaCode **сервисный токен / API-ключ**. Без него — 401 (см. п.3).

---

## 8. Эндпоинты одним списком

```
# Публичный
https://gigacode.ru/api/v2/config
https://gigacode.ru/api/v2/auth/plugin
https://gitverse.ru/services/gigacode/add-account?code=<device_code>&ide=cli/mac

# Корпоративный
https://gigacode.sberbank.ru/api/v2/config
https://gigacode.sberbank.ru/api/v2/auth/plugin
https://gigacode.sberbank.ru/api/v2/chat/completions
https://gigacode.sberbank.ru/connect?code=<device_code>&ide=gigacode-desktop/linux
https://gigacode.sberbank.ru/oidc/callback
https://auth-dbz.delta.sbrf.ru/auth/realms/sigma/protocol/openid-connect/auth   # OIDC
```
