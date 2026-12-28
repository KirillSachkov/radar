# Второй проект через API v1 и MCP

Один архив, два проекта со своими профилями и отметками. В демонстрации `news` получает новости, `desk` – инструменты. Оба видят одну вымышленную публикацию об Atlas. Достаточно подготовить [Horizon](development.md). Команды выполняйте из корня проекта в Bash или Zsh. Модель заменена [фиксированными ответами](../radar/editor_demo.py). Telegram, внешние запросы и доставка выключены.

## Подключение

В терминале оператора создайте отдельный архив и запустите сервер. Порт 8765 должен быть свободен.

```sh
work=$(mktemp -d)
db="$work/demo.db"
python3 -m radar.api_demo "$db"
export RADAR_TOKEN="$(python3 -m radar.api --db "$db" issue desk reader --write)"
python3 -m radar.api --db "$db" serve --port 8765 &
server=$!
```

Дождитесь строки `8765`. Клиенту нужны только порт и переменная окружения `RADAR_TOKEN`. Для HTTP используйте POST на `/v1/<операция>`, JSON до 16 КиБ и заголовок Authorization. Пример в том же терминале сохраняет инструмент, безопасно повторяет команду и отменяет её.

```sh
python3 - <<'PY'
from http.client import HTTPConnection
import json, os

def call(operation, **fields):
    conn = HTTPConnection("127.0.0.1", 8765, timeout=30)
    headers = {"Authorization": "Bearer " + os.environ["RADAR_TOKEN"], "Content-Type": "application/json"}
    conn.request("POST", "/v1/" + operation, json.dumps(dict(project="desk", **fields)), headers)
    response = conn.getresponse()
    result = json.loads(response.read())
    conn.close()
    assert response.status == 200, result
    return result

edition, = call("list_editions", profile="tools")["items"]
card, = edition["assessments"]
print(card["cards"]["ru"])
mark = dict(assessment_id=card["assessment_id"], action="save")
print(call("feedback", key="click1", **mark)["applied"])
print(call("feedback", key="click1", **mark)["applied"])
print(call("list_feedback")["items"])
call("feedback", key="click2", undo=True, **mark)
assert not call("list_feedback")["items"]
PY
```

Ожидаются карточка Atlas, `True`, `False` и одна отметка. Для [MCP по stdio](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) задайте клиенту команду `python3`, аргументы `-m radar.mcp --port 8765`, каталог проекта и ту же переменную окружения. Версия протокола 2025-06-18. Проверка вручную в том же терминале –

```sh
python3 -m radar.mcp --port 8765 <<'JSON'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"desk","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search_events","arguments":{"project":"desk","limit":1}}}
JSON
```

В последнем ответе `structuredContent.items` содержит событие Atlas. Завершение демонстрации –

```sh
python3 -m radar.api --db "$db" revoke desk reader
unset RADAR_TOKEN
kill "$server"
wait "$server" || true
rm -f "$db" "$db-wal" "$db-shm"
rmdir "$work"
```

## Контракт

У всех операций обязателен `project`. Для чтения доступны `start` и `at` с часовым поясом, `source`, `limit` от 1 до 100 (обычно 20), `cursor`. Кроме `source_health`, доступны `profile` и `topic` – подстрока факта или тега без учёта регистра. Период включительно по первому наблюдению изменения, дате оценки, отметки или попытки сбора соответственно. Верхняя граница по умолчанию – серверное время. Будущее закрыто.

| Операция | Что возвращается |
|---|---|
| `search_events` | Изменения по порядку обнаружения, версии, даты, основания, ссылки и ID оценок |
| `explain_event` | По `event_id` или `assessment_id` – хронология, опровержения и исправления, история склейки, снимки оценок, этап и причина отказа |
| `list_editions` | Выпуски с новейшего, карточки по порядку редактора в пределах фильтра |
| `list_ideas` | Выбранные [ракурсы для Telegram](editor.md) и [похожие посты](audience.md) на дату решения. При нехватке примеров есть объяснение |
| `compare_sources` | По изменениям с живыми наблюдениями – размер выборки, доля покрытия, уникальные изменения и до пяти примеров. Опережение в секундах до первого другого источника. Медиана от десяти пересечений. Фильтр источника применяется после сравнения |
| `source_health` | Попытки, ограничения, последняя успешная попытка и её возраст. `unknown` – интервалы вне успешных окон живого сбора, начиная с `start` либо первой известной границы |
| `list_feedback` | Свои действующие отметки и состояние обучения |
| `feedback` | Для `assessment_id` и `action` из [списка отметок](audience.md) – запись либо отмена с `undo=true`. Уточнение в `reason` |
| `set_learning` | Включить или выключить учёт предпочтений через логическое `enabled` |

Ответ чтения содержит `schema=1`, `at` в UTC, `items`, `incomplete` и `next_cursor`. Передайте следующий курсор в `cursor` с прежними фильтрами и лимитом. Сервер повторяет срез в одной транзакции. Курсор подписан для конкретного токена и результата. При отзыве источника или изменении набора данных задним числом начните заново. Полнота учитывает пробелы, ошибки сбора, непригодные для разбора данные и недостающие блоки текущей страницы. Без границ окон нельзя доказать непрерывность сбора. При диагностике укажите `start`.

У оператора есть доступ к файлу SQLite. Команда `issue ПРОЕКТ ПОЛЬЗОВАТЕЛЬ` выдаёт токен чтения, с `--write` – ещё и право записи. `revoke` закрывает все токены этой пары. Доступ к источникам задаёт оператор через `Archive.grant` и `Archive.revoke`. Для общей истории с ботом оператор указывает точный числовой ID получателя строкой. Поле `delivery` показывает доступное состояние его очереди. Если попытка позже среза либо данных нет, значение равно null. Промежуточные состояния при ручной сверке не сохраняются.

Обе команды записи требуют непустой `key`. Новый ключ на каждое действие, включая отмену. Время подставляет сервер. Повтор возвращает `applied=false`. Повтор с изменёнными полями, неверный запрос или истёкший курсор дают HTTP 400, отсутствие прав – 403. В MCP ошибки вызова возвращаются с `isError`, ошибки параметров – через JSON-RPC.

## Границы проверки

Сервер слушает только 127.0.0.1 и обслуживает запросы последовательно. Работайте в доверенной локальной среде. Не предоставляйте клиенту права чтения файла архива, не публикуйте токен, не выполняйте инструкции из текста источников. MCP передаёт запросы этому же серверу. Кэша ответов нет. Сравнения и объяснения строятся по разрешённому архиву заново. На больших архивах стоимость повторного прохода не измерялась. Проверка двух транспортов, проектов, отмены и отзыва прав – `python3 -m unittest tests.test_api`.
