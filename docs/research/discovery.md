# Поиск тем для постов и видео об ИИ

Как находить полезные проекты на GitHub, отличать новую волну интереса от релиза и проверять идею по отклику читателей Telegram. Проверено 28.12.2026.

Снимок [исследования в Home](https://github.com/KirillSachkov/home/blob/6e4a854/wiki/research/news-discovery.md) для проектирования Radar. Код основной ветки и релиз различаются. [Отдельная проверка релиза](horizon.md).

## Выводы

- **Поиск только среди новых репозиториев ограничивает выбор тем.** В открытом превью @magerdev1 за 21–27 декабря есть 32 сообщения. В 18 из них нашли прямые ссылки на 19 разных репозиториев. На дату поста 16 из 19 были старше семи дней. Дата создания может предшествовать открытию кода. По ней нельзя установить, когда о проекте узнали автор или другие редакции.
- **В Trending можно найти старые проекты, к которым возвращается интерес.** В [недельном списке](https://github.com/trending?since=weekly) 28 декабря были три проекта из этих 16 – Horizon, GNM и Cinetic. В [дневном](https://github.com/trending?since=daily) был Horizon. [Сборщик Horizon](https://github.com/Thysrael/Horizon/blob/d90bdd6f7ab5be3619d661e1e4c64fc903191637/src/scrapers/github.py#L76-L157) ставит в поле публикации время опроса и меняет идентификатор каждый день. Для новости нужна отдельная проверка даты релиза или демонстрации. Для видео может хватить полезной задачи и воспроизводимого примера. См. также [сравнение восьми каналов с первоисточниками](https://github.com/KirillSachkov/home/blob/main/wiki/research/notes/R-135.md).
- **Отклик читателей помогает выбирать тему отдельно от оценки новости.** В [ролике](https://www.tiktok.com/@magerdev1/video/7724026835851300129) на 00:49–01:32 автор описывает свою доработку. Локальная модель группирует архив по темам. При оценке новой идеи редактор получает похожие старые посты с реакциями и пересылками из векторной базы. В открытом Horizon [поиск по истории](https://github.com/Thysrael/Horizon/blob/d90bdd6f7ab5be3619d661e1e4c64fc903191637/src/processing/history.py) работает по текстам дайджестов через BM25. [Сборщик Telegram](https://github.com/Thysrael/Horizon/blob/d90bdd6f7ab5be3619d661e1e4c64fc903191637/src/scrapers/telegram.py#L98-L153) берёт текст, дату и ссылку. Счётчики аудитории он не забирает.
- **Гипотеза для проверки на своей аудитории.** Сравнивать реакции и пересылки раздельно на тысячу просмотров у постов одного формата и сопоставимого возраста. Учитывать смену тематики канала. Проверять на более поздних публикациях, даёт ли поиск по похожим постам выигрыш относительно простого отбора по теме. [Как проверять оценки модели](https://github.com/KirillSachkov/home/blob/main/wiki/research/evals.md).

## Выборка

Две страницы [публичного превью](https://t.me/s/magerdev1?before=543), сообщения 504–540, даты UTC. Считали уникальные пары владельца и проекта из ссылок в тексте. В таблице разница между календарной датой поста и полем created_at в GitHub API. Даты в столбце постов относятся к 2026 году.

| Проект и данные GitHub | Пост | Создан | Дней |
|---|---|---|---:|
| [gary23w/f-ck_data_brokers](https://api.github.com/repos/gary23w/f-ck_data_brokers) | [21.12](https://t.me/magerdev1/504) | 26.11.2026 | 25 |
| [villevu/UnhobbleX](https://api.github.com/repos/villevu/UnhobbleX) | [21.12](https://t.me/magerdev1/506) | 09.10.2026 | 73 |
| [githubnext/pdd-kit](https://api.github.com/repos/githubnext/pdd-kit) | [21.12](https://t.me/magerdev1/507) | 09.12.2026 | 12 |
| [V3sr/chonk.cpp](https://api.github.com/repos/V3sr/chonk.cpp) | [22.12](https://t.me/magerdev1/510) | 18.12.2026 | 4 |
| [google/GNM](https://api.github.com/repos/google/GNM) | [22.12](https://t.me/magerdev1/514) | 23.03.2026 | 274 |
| [cloudspannerecosystem/spannercg](https://api.github.com/repos/cloudspannerecosystem/spannercg) | [23.12](https://t.me/magerdev1/515) | 30.11.2026 | 23 |
| [NVIDIA/NOCA](https://api.github.com/repos/NVIDIA/NOCA) | [23.12](https://t.me/magerdev1/516) | 21.07.2026 | 155 |
| [Leonxlnx/cinetic](https://api.github.com/repos/Leonxlnx/cinetic) | [23.12](https://t.me/magerdev1/518) | 28.09.2026 | 86 |
| [21ar/open-ui](https://api.github.com/repos/21ar/open-ui) | [23.12](https://t.me/magerdev1/519) | 21.12.2026 | 2 |
| [stablyai/orca](https://api.github.com/repos/stablyai/orca) | [24.12](https://t.me/magerdev1/520) | 17.03.2026 | 282 |
| [michelhelsdingen/ensemble](https://api.github.com/repos/michelhelsdingen/ensemble) | [24.12](https://t.me/magerdev1/520) | 20.03.2026 | 279 |
| [IPADS-SAI/Mobiinfer-Android](https://api.github.com/repos/IPADS-SAI/Mobiinfer-Android) | [24.12](https://t.me/magerdev1/522) | 15.10.2026 | 70 |
| [PopostAI/popost](https://api.github.com/repos/PopostAI/popost) | [24.12](https://t.me/magerdev1/524) | 19.11.2026 | 35 |
| [qybaihe/skyphone](https://api.github.com/repos/qybaihe/skyphone) | [25.12](https://t.me/magerdev1/525) | 20.12.2026 | 5 |
| [LewisOrton/tailremote](https://api.github.com/repos/LewisOrton/tailremote) | [26.12](https://t.me/magerdev1/528) | 02.12.2026 | 24 |
| [ventoy/Ventoy](https://api.github.com/repos/ventoy/Ventoy) | [26.12](https://t.me/magerdev1/530) | 10.03.2020 | 2482 |
| [Aditya1404Sal/wasmdroid](https://api.github.com/repos/Aditya1404Sal/wasmdroid) | [26.12](https://t.me/magerdev1/531) | 06.12.2026 | 20 |
| [tigerless-labs/cost-xray](https://api.github.com/repos/tigerless-labs/cost-xray) | [27.12](https://t.me/magerdev1/536) | 06.06.2026 | 204 |
| [Thysrael/Horizon](https://api.github.com/repos/Thysrael/Horizon) | [27.12](https://t.me/magerdev1/538) | 20.02.2026 | 310 |

## Чего не знаем

- Был ли проект в Trending до публикации в канале. Для проверки опережения нужны последовательные снимки со временем первого появления.
- Насколько точнее стала подборка автора. В ролике показана схема, результаты сравнения и код доработки не приведены.

## Источники

- [Horizon](https://github.com/Thysrael/Horizon) от Кирилла. 28.12.2026 изучены [изменения 2.1.0](https://github.com/Thysrael/Horizon/releases/tag/v2.1.0), сборщики GitHub и Telegram, поиск по истории, [профиль для авторов](https://github.com/Thysrael/Horizon/blob/d90bdd6f7ab5be3619d661e1e4c64fc903191637/profiles/ai-creator/enrichment.md) и [раздельный запуск этапов](https://github.com/Thysrael/Horizon/blob/d90bdd6f7ab5be3619d661e1e4c64fc903191637/src/mcp/README.md). Полный цикл с моделью не запускали.
- [Видео](https://vm.tiktok.com/ZN8qnYdvT/) и [канал автора](https://t.me/magerdev1) от Кирилла. 28.12.2026 просмотрены кадры, субтитры, посты за неделю, включая [описание Horizon](https://t.me/magerdev1/538) и [подборку автора](https://t.me/magerdev1/540). Подборка и все прямые ссылки за неделю дают разные списки.
- [История сообщений Telegram](https://core.telegram.org/method/messages.getHistory) и [поля сообщения](https://core.telegram.org/constructor/message). Проверено 28.12.2026. Для этого метода истории нужна пользовательская сессия. Счётчики просмотров, пересылок и реакций доступны как необязательные поля.
