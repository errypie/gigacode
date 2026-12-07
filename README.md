# gigacode-serve

Аналог `qwen serve` для корпоративного gigacode: живые сессии агента через `gigacode --acp`,
веб-интерфейс, в котором видно мысли агента, вызовы инструментов, план и запросы разрешений,
и HTTP API для своих программ (включая OpenAI-совместимый).

Только стандартная библиотека Python 3.8+, без pip и без внешних CDN.

## Запуск

```bash
python3 server.py --workdir /путь/к/проекту
```

Откройте http://127.0.0.1:8765.

- **Слева** — все сессии, включая запросы из API. Цветная точка показывает состояние:
  зелёная — готова, синяя — работает, оранжевая — ждёт разрешения, красная — агент упал.
- **В ленте** — ваши сообщения, размышления агента, план, вызовы инструментов
  (аргументы и результат), запросы разрешений с кнопками и итог хода.
- **«Диагностика»** — stderr процесса агента и полный журнал событий. Смотрите сюда,
  когда что-то сломалось.

Под капотом каждая сессия — отдельный процесс `gigacode --acp --approval-mode auto-edit`.

## Параметры

| Флаг | Env | По умолчанию | Что делает |
|---|---|---|---|
| `--port` | `GIGACODE_PORT` | 8765 | порт |
| `--host` | `GIGACODE_HOST` | 127.0.0.1 | `0.0.0.0` — открыть в сеть (тогда обязательно `--token`) |
| `--workdir` | `GIGACODE_WORKDIR` | `./workspace` | каталог по умолчанию. **Агент может править в нём файлы** |
| `--cmd` | `GIGACODE_CMD` | `gigacode` из PATH | своя команда запуска CLI |
| `--approval-mode` | `GIGACODE_APPROVAL_MODE` | auto-edit | plan / default / auto-edit |
| `--api-backend` | `GIGACODE_API_BACKEND` | acp | как выполнять `/api/chat` и `/v1`: `acp` — через живую сессию (видно в UI), `cli` — старый `gigacode -p` |
| `--api-permission` | `GIGACODE_API_PERMISSION` | reject | что делать с запросами разрешений в `/api/chat` и `/v1`: `reject` (как в `-p`), `allow`, `ask` (ждать кнопку в UI) |
| `--timeout` | `GIGACODE_TIMEOUT` | 1800 | предел одного хода, с |
| `--permission-timeout` | `GIGACODE_PERMISSION_TIMEOUT` | 1800 | сколько ждать ответа на запрос разрешения, потом — отказ |
| `--max-sessions` | `GIGACODE_MAX_SESSIONS` | 16 | живых сессий одновременно |
| `--max-pending-prompts` | `GIGACODE_MAX_PENDING` | 5 | очередь запросов на сессию |
| `--idle-timeout` | `GIGACODE_IDLE_TIMEOUT` | 1800 | закрывать простаивающие сессии без зрителей, с |
| `--token` | `GIGACODE_TOKEN` | — | требовать `Authorization: Bearer <token>` |

### Вход в managed-режиме (gigacode 26.11+)

С версии 26.11 `gigacode --acp` не входит в учётку сам — он ждёт токен и конфигурацию
бэкенда от клиента (так делает десктоп). Без этого `session/new` молча висит. Сервер
получает токен сам: по `device_code` запрашивает свежий JWT (живёт ~10 минут), подхватывает
конфигурацию бэкенда и раздаёт токен сессиям. **Десктоп держать включённым не нужно.**

Источник `device_code` — любой из двух:
- файл токена десктопа (`~/.gigacode-desktop/gigacode_token.json`) — `device_code` берётся из JWT;
- либо напрямую: `--device-code-file ~/.gigacode/device_id` (файл CLI) или `--device-code <код>`.
  Так десктоп не нужен совсем — нужен только один раз выполненный вход в браузере.

| Флаг | Env | По умолчанию | Что делает |
|---|---|---|---|
| `--desktop-auth` | `GIGACODE_DESKTOP_AUTH` | auto | `auto` — включить, если есть файл токена или задан `device_code`; `on` — всегда; `off` — не передавать (старые версии CLI) |
| `--device-code` | `GIGACODE_DEVICE_CODE` | — | `device_code` напрямую (секрет) |
| `--device-code-file` | `GIGACODE_DEVICE_CODE_FILE` | — | файл с `device_code`, напр. `~/.gigacode/device_id` |
| `--login` | `GIGACODE_LOGIN` | из токена | логин (email) в запросе токена |
| `--plugin-name` | `GIGACODE_PLUGIN_NAME` | `cli` | имя клиента (как `ide=` в ссылке входа) |
| `--env-name` | `GIGACODE_ENV_NAME` | `linux` | окружение: `linux` / `mac` / `win` |
| `--env-version` | `GIGACODE_ENV_VERSION` | `1.0` | версия ОС (непустая — config требует claim) |
| `--locale` | `GIGACODE_LOCALE` | `ru` | `ru` / `eng` |
| `--creds-file` | `GIGACODE_CREDS_FILE` | `~/.gigacode-desktop/gigacode_token.json` | файл с JWT-токеном десктопа (если им пользуемся) |
| `--config-url` | `GIGACODE_CONFIG_URL` | авто | config-эндпоинт; по умолчанию из `iss` токена → `configUrl.txt` рядом с бинарём → публичный |
| `--config-file` | `GIGACODE_CONFIG_FILE` | — | готовая конфигурация бэкенда (json) вместо запроса |
| `--plugin-version` | `GIGACODE_PLUGIN_VERSION` | `26.11.141` | напр. `26.11.164` |
| `--self-refresh` | `GIGACODE_SELF_REFRESH` | auto | `auto` — сервер сам обновляет токен по `device_code`; `off` — только читать файл десктопа |
| `--auth-url` | `GIGACODE_AUTH_URL` | `.../api/v2/auth/plugin` рядом с config-url | эндпоинт обновления токена |
| `--auth-header` | — | — | доп. заголовок для входа, `'Имя: значение'` (можно несколько) |
| `--insecure` | `GIGACODE_INSECURE=1` | выкл | не проверять TLS-сертификат бэкенда (корп. CA) |
| `--token-refresh-buffer` | `GIGACODE_TOKEN_REFRESH_BUFFER` | 120 | обновлять токен за N секунд до истечения |

```bash
# без десктопа: device_code из файла CLI, сервер сам получает и обновляет токен.
python3 server.py --workdir /путь \
  --device-code-file ~/.gigacode/device_id \
  --login you@sigma.sbrf.ru --plugin-name cli --env-name linux \
  --config-url https://gigacode.sberbank.ru/api/v2/config --insecure

# первый раз нужно один раз войти в браузере (Сбер ID) — командой `gigacode` или по ссылке
# connect?code=<device_code>; дальше сервер обновляет токен сам, десктоп не нужен.

# вариант с файлом десктопа (если он используется): всё берётся само.
python3 server.py --workdir /путь
```

> Поля запроса токена должны совпадать с теми, что принял сервер: `plugin_name=cli`,
> `env_name=linux`, **непустой** `env_version`, `locale=ru`. Пустое `env_version` → config
> вернёт `400 missing required claims`. Проверить прямой путь без сервера — `gigacode_chat.py`.

Состояние токена: `GET /auth/status` (без самого токена — срок, источник, модели, при
необходимости ссылка входа). Принудительно обновить: `POST /auth/refresh`. То же в «Диагностике».

### Настройки сервера (файл + веб)

Параметры берутся по приоритету: **флаг → переменная окружения → файл → умолчание**.
Файл — `~/.gigacode-serve/settings.json` (переопределяется `--settings-file`).

```bash
python3 server.py --save-settings --device-code-file ~/.gigacode/device_id --plugin-name cli  # записать и выйти
python3 server.py --no-settings ...                                                            # не читать файл
```

Через API: `GET /settings` (значения и их источник; секреты — только факт наличия),
`POST /settings` (меняет редактируемые не-секретные ключи; требует перезапуска сервера).
Секреты (`token`, `device_code`, `auth_header`) через веб не отдаются и не меняются.

## API живых сессий (как у qwen serve)

```bash
# создать сессию (sessionScope "thread" — всегда новая; "single" — подключиться к живой в том же каталоге)
curl -s -X POST localhost:8765/session -d '{"sessionScope": "thread", "permissionPolicy": "ask"}'
# -> {"sessionId": "…", "workspaceCwd": "…", "attached": false, "modes": {…}, …}

# отправить сообщение (встаёт в очередь, ответ — 202)
curl -s -X POST localhost:8765/session/$SID/prompt -d '{"prompt": [{"type": "text", "text": "Найди баги в main.py"}]}'
# -> {"promptId": "…", "lastEventId": 12}

# смотреть всё, что делает агент (SSE). Last-Event-ID: 0 — с начала сессии
curl -N -H "Last-Event-ID: 0" localhost:8765/session/$SID/events

# состояние: работает ли, ждёт ли разрешения и какого
curl -s localhost:8765/session/$SID/status

# ответить на запрос разрешения (requestId и optionId — из события permission_request или из status)
curl -s -X POST localhost:8765/session/$SID/permission/$REQUEST_ID -d '{"outcome": "selected", "optionId": "proceed_once"}'

curl -s -X POST localhost:8765/session/$SID/cancel                              # остановить текущий ход
curl -s -X POST localhost:8765/session/$SID/approval-mode -d '{"mode": "plan"}' # сменить режим
curl -s "localhost:8765/session/$SID/export?format=md"                          # выгрузить переписку
curl -s -X DELETE localhost:8765/session/$SID                                   # закрыть
```

Все маршруты:

| Метод | Путь | |
|---|---|---|
| POST | `/session` | создать / подключиться: `cwd`, `sessionScope`, `permissionPolicy` (`ask`/`allow`/`reject`), `displayName` |
| GET | `/session` | список сессий (своё расширение) |
| GET | `/session/{id}/status` | состояние, ожидающие разрешения, режимы, использование контекста |
| GET | `/session/{id}/events` | SSE: `id:` / `event:` / `data:`, дочитка по `Last-Event-ID` |
| POST | `/session/{id}/prompt` | `{prompt: [{type, text}]}` → 202 `{promptId}` |
| POST | `/session/{id}/cancel` | отменить текущий ход (очередь остаётся) |
| GET | `/session/{id}/pending-prompts` | очередь |
| POST | `/session/{id}/permission/{requestId}` | `{outcome: "selected", optionId}` или `{outcome: "cancelled"}` |
| POST | `/permission/{requestId}` | то же без id сессии |
| POST | `/session/{id}/approval-mode` | `{mode}` |
| POST | `/session/{id}/model` | `{modelId}` |
| PATCH | `/session/{id}/metadata` | `{displayName}` |
| POST | `/session/{id}/heartbeat` | |
| GET | `/session/{id}/transcript` | `?cursor=&limit=` — события страницами |
| GET | `/session/{id}/export` | `?format=md|json` |
| DELETE | `/session/{id}` | закрыть |
| GET | `/health`, `/health?deep=1`, `/capabilities` | |

Основные события в потоке:

| Событие | Что значит |
|---|---|
| `session_update` | всё от агента; `data.update.sessionUpdate`: `agent_thought_chunk` (мысли), `agent_message_chunk` (ответ), `tool_call` / `tool_call_update`, `plan`, `user_message_chunk`, `usage_update`… |
| `permission_request` / `permission_resolved` | агент просит разрешение / решение принято (`by`: client, policy, timeout) |
| `pending_prompt_added` / `_started` / `_completed` | очередь запросов |
| `turn_complete` / `turn_error` | ход закончен (`stopReason`) / ошибка (`message`, `code`) |
| `agent_stderr` | stderr процесса агента |
| `session_died` / `session_closed` | агент упал (`returncode`, `stderrTail`) / сессия закрыта |

## Разовые запросы

Если история не нужна, а нужен просто ответ — их тоже видно в интерфейсе (с меткой `api`/`openai`),
ответ содержит `sessionId` для поиска.

```bash
curl -s localhost:8765/api/chat -d '{"prompt": "Что такое REST?"}'
# {"response": "...", "sessionId": "...", "stopReason": "end_turn", "elapsed": 12.4}
```

Поля: `prompt` **или** `messages` (`[{role, content}]`), опционально `cwd` и `stream: true`
(SSE: `{"type":"delta","text":…}`, `{"type":"done",…}`, `{"type":"error",…}`).

OpenAI-совместимый `POST /v1/chat/completions` (+ `GET /v1/models`) — для openai SDK, LangChain, плагинов IDE.
Токен не нужен, если сервер запущен без `--token` (SDK требует строку — передайте любую):

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="x")
r = client.chat.completions.create(model="gigacode", messages=[{"role": "user", "content": "Привет"}])
print(r.choices[0].message.content)
```

### Прямой OpenAI-прокси к модели (для qwen-code и др.)

`POST /proxy/v1/chat/completions` (+ `GET /proxy/v1/models`) — **не агент**, а прямой проброс
на чат-эндпоинт бэкенда GigaCode со **свежим токеном** (его держит сервер по `device_code`).
Клиент получает чистую модель и про токены не знает — удобно для qwen-code и любого
OpenAI-клиента, который берёт статический ключ один раз (токен GigaCode живёт 10 минут,
а прокси подставляет свежий на каждый запрос). Нужен включённый managed-режим (есть `device_code`).

```bash
# qwen-code (и любой OpenAI-клиент):
export OPENAI_BASE_URL=http://127.0.0.1:8765/proxy/v1
export OPENAI_API_KEY=local        # любой; прокси подставит настоящий токен сам
export OPENAI_MODEL=Qwen4-35B-262k # имя из GET /proxy/v1/models
qwen
```

Отличие от `/v1`: `/v1` идёт через агента `gigacode --acp` (инструменты, правка файлов, видно в UI),
а `/proxy/v1` — напрямую в модель (быстрее, без инструментов; «руки» обеспечивает сам клиент).
Если сервер запущен с `--token`, передайте его же в `OPENAI_API_KEY`.

Из Python без зависимостей — [client.py](client.py):

```python
from client import GigaCodeClient
gc = GigaCodeClient("http://127.0.0.1:8765")
print(gc.ask("Привет"))

# живая сессия: события по мере появления
sid = gc.create_session(permission_policy="allow")
gc.prompt(sid, "Объясни структуру проекта")
for ev in gc.events(sid, last_event_id=0, until_turn_end=True):
    print(ev["type"], ev["data"].get("update", {}).get("sessionUpdate", ""))
```

## Отличия от qwen serve

- Каждая сессия — отдельный процесс `gigacode --acp`; одна рабочая папка на сервер по умолчанию
  (другая — через `cwd`).
- Не сделано: `/session/{id}/load` и `/resume` (восстановление после перезапуска), файловые
  маршруты (`/file`, `/list`, `/glob`…), политики голосования за разрешения (у нас — «кто первый»),
  rate limit. CORS открыт для всех — не выставляйте сервер в сеть без `--token`.
- Журнал событий хранится в памяти (8000 последних на сессию), после перезапуска сервера пропадает.

## Проверка без gigacode

```bash
python3 server.py --cmd "python3 $PWD/tests/fake_acp_agent.py"
```

Фейковый агент: слово `TOOL` в запросе — вызов инструмента с запросом разрешения, `SLOW` — 10 с
размышлений (можно проверить «Стоп»), `CRASH` — падение процесса. Для старого режима:
`--api-backend cli --cmd "python3 $PWD/tests/fake_gigacode.py"`.
