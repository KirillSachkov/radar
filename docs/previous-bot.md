# Прежний бот: память, архив, возврат

До 29.12.2026 новости присылал ai-news-bot. Он остановлен, теперь новости присылает только [Radar](desk.md). Решение – [SPEC](../SPEC.md#radar-вместо-ai-news-bot).

## Что перешло в Radar

[memory.py](../radar/memory.py) читает копию базы прежнего бота и записывает в базу Radar:

- **Истории за 30 дней** – что он прислал. Они стоят в `assessments` со статусом `carried`: редактор и автор карточки сверяются с ними как с собственными. Настоящее продолжение приходит со строкой «Раньше приходило». Через 30 дней после отправки история перестаёт участвовать в сверке.
- **Все оценки** становятся отметками с прежними датами: 👍 – «Интересно», 👎 с любой причиной – «Мимо», «уже знал», «повтор» и «старое» – такими же. Закладка на присланную историю попадает в «Избранное». Оценённая история старше 30 дней нужна только своей отметке.

```sh
python3 -m radar.memory --db /var/lib/radar/radar.db --copy <копия news.db>
```

Команда ничего не отправляет и не обращается к моделям. Повторный запуск добавляет только новое. Останавливать Radar не нужно.

## Архив

На сервере из [настроек](agents/project-settings.md#release):

- `/var/backups/ai-newsbot/final/` – база на момент остановки `news.db.gz`, код с настройками и ключами `code.tar.gz`, служба `ai-newsbot.service`. Доступ только у root.
- `/opt/ai-news-bot` – рабочая папка бота, оставлена как была.

Вторая копия базы и история кода – на Mac владельца, `~/Work/Artifacts/ai-news-bot-archive`. Код есть и в [репозитории](https://github.com/KirillSachkov/ai-news-bot).

## Возврат

```sh
systemctl enable --now ai-newsbot
```

Бот начнёт с последних 24 часов: обычные новости старше 12 часов он не присылает. О том, что за это время прислал Radar, он не знает и может повторить. Ключ моделей у них общий, поэтому перед возвратом остановите Radar (`systemctl disable --now radar-collect`) или решите, что нужны оба. «Пауза» в чате расход Radar не останавливает: разбор идёт и на ней.

Если `/opt/ai-news-bot` пропала, сначала восстановите её от root:

```sh
cd /var/backups/ai-newsbot/final
tar -xpzf code.tar.gz -C /opt
install -d -o newsbot -g newsbot -m 700 /opt/ai-news-bot/state
gunzip -c news.db.gz > /opt/ai-news-bot/state/news.db
chown newsbot:newsbot /opt/ai-news-bot/state/news.db
cp ai-newsbot.service /etc/systemd/system/ && systemctl daemon-reload
```
