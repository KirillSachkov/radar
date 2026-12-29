# Проверки Horizon по режимам

28.12.2026 · [Horizon 2.1.0, 0bb2e09](../radar/horizon.json) · [Требования](horizon-coverage.md) · [Повтор и сравнение версий](horizon-update.md)

В столбце «Офлайн» указано, что требовалось получить и что подтвердили тесты с фиксированными ответами. Для всех строк на эту дату **живой проверки нет**. Последний столбец указывает, что понадобится для неё. После разрешённого подключения для каждой цели отдельно записывают дату, SHA, обезличенный результат и ограничения. Отказ одного получателя не разрешает отправку остальным.

## Поток

Входы H01–H10 – одноимённые ключи в [настройках и HTTP-ответах](../examples/sources.json), окно 27–28 декабря UTC. Общая проверка всех 24 вариантов – [отказ 403 без продвижения курсора](../tests/test_sources.py). [Параметры, ограничители и адреса](sources.md).

| ID | Режим и вход | Офлайн | Тест | Живая проверка требует |
|---|---|---|---|---|
| H01 | events, weekly, monthly | PushEvent с коммитом, два периода, фильтры языков | [test_charts_filtered_by_language_and_account_event](../tests/test_sources.py) | GitHub и API |
| H01 | releases, trending | Два тега. Повторный дневной рейтинг даёт новый замер без даты релиза | [test_release_dates_are_distinct_from_daily_chart_observations](../tests/test_sources.py) | GitHub и API |
| H02 | hn, min_score | Статья и обсуждение, пять комментариев | [test_discussion_and_original_remain_linked_with_limited_comments](../tests/test_sources.py) | API Hacker News |
| H03 | rss, atom, trafilatura, firecrawl, outcrawl, specstream | Анонс, полный текст, извлечение и неполная запись после отказа | [test_feed_full_text_and_extraction_failures](../tests/test_sources.py) | Лента и страницы, у внешних сервисов ключ и лимит |
| H04 | subreddit, reddit-user | Сортировка и период в настройках, оригинал и один комментарий | [test_discussion_and_original_remain_linked_with_limited_comments](../tests/test_sources.py) | Доступ Reddit |
| H05 | telegram | Посты 31–33 с общей подписью и пустое превью | [test_signature_is_a_link_and_never_replaces_telegram_identity](../tests/test_sources.py) | Публичное превью |
| H06 | x-user, x-search | Apify, поиск и ответы | [test_x_profile_search_and_apify_replies](../tests/test_sources.py) | Ключ и лимит Apify |
| H06 | x-browser | Лента, отказ от поиска без Apify | [test_isolated_browser_and_optional_financial_provider](../tests/test_sources.py) | Шлюз Playwright и сессия |
| H07 | bsky-user, bsky-search | Один ID, два совпадения с фильтрами | [test_bluesky_independent_target_filters_and_origins](../tests/test_sources.py) | API Bluesky |
| H08 | openbb-news, openbb-filings | Список DEMO, yfinance, документ sec, точность до дня | [test_isolated_browser_and_optional_financial_provider](../tests/test_sources.py) | Шлюз OpenBB и провайдер |
| H09 | gdelt | Английский, сутки, одна запись, дата индексирования | [test_search_distinguishes_indexing_aggregator_and_publisher](../tests/test_sources.py) | GDELT |
| H10 | google-news | US, агрегатор и проверенный переход | [test_search_distinguishes_indexing_aggregator_and_publisher](../tests/test_sources.py) | Google News и издатель |

Для H11–H17 используем [две ленты](../examples/feed-1.xml), [пример Atlas](../examples/editor.json), [профили и обработку](editor.md), [модели и бюджет](models.md). Настройки каждого дополнительного случая находятся в самом тесте.

| ID | Режим и вход | Офлайн | Тест | Живая проверка требует |
|---|---|---|---|---|
| H11 | RSS, два ID, один URL | После объединения на копиях видны оба ID | [test_native_url_groups_retain_trace_to_independent_originals](../tests/test_horizon.py) | Ленты |
| H11 | Два источника с одним адресом в редакторе | Для группы видны два исходных ID, два изменения и решение split. Обе карточки остались в выпуске | [test_editor_records_upstream_group_and_preserves_distinct_changes](../tests/test_editor.py) | Имитатор модели |
| H11 | Два окна с пересечением | Отчёт и повтор без удвоения | [test_two_windows_and_offline_read_after_restart](../tests/test_horizon.py) | Ленты |
| H12 | tech-news, tech-blog, finance-news, ai-creator, flightsim-news | Пять независимых решений по Atlas | [test_bilingual_edition_preserves_profile_order_and_disappears_on_revoke](../tests/test_editor.py) | API и лимит |
| H12 | Свой science, auto, default_profile | Классификация внутри разрешённых профилей и запасной профиль | [test_auto_routes_only_inside_the_source_catalog_and_falls_back](../tests/test_editor.py) | API и лимит |
| H13 | Оценка 8, пороги 7 и 9, теги и причина | Один отбор и один отказ | [test_independent_assessments_under_builtin_policies](../tests/test_editor.py) | API и лимит |
| H13 | Ошибка ответа API | Отказ и восстановление | [test_malformed_analysis_can_recover_and_no_unknown_charge_is_repeated](../tests/test_editor.py) | API и лимит |
| H14 | topic_dedup включён и выключен | Повторная оценка и порог до квоты | [test_topic_merge_reanalyzes_and_rechecks_threshold_before_quota](../tests/test_editor.py) | API и лимит |
| H14 | Рубрики, квоты категорий и профилей | Ограничение подборки, порядок и причины отсева | [test_quotas_by_profile_and_by_category](../tests/test_editor.py) | API и лимит |
| H15 | Блоки, вход без ссылки | Обязательный блок проверен отдельно | [test_no_url_and_missing_mandatory_block_are_independent](../tests/test_editor.py) | API и лимит |
| H15 | web_search | Разрешённый блок, таймаут, неполное обогащение | [test_scoped_web_tools_and_search_timeout](../tests/test_editor.py) | Шлюз и лимит |
| H15 | Запрет инструмента | Инструкция в тексте не запускает поиск | [test_tool_injection_cannot_trigger_search_for_disallowed_block](../tests/test_editor.py) | Шлюз и лимит |
| H15 | history_search | История только своего проекта | [test_history_search_returns_project_digest_and_tracks_dependency](../tests/test_editor.py) | Дайджесты проекта |
| H16 | ru и en | Обзор, карточки и Markdown, порядок, дата и ссылки | [test_bilingual_edition_preserves_profile_order_and_disappears_on_revoke](../tests/test_editor.py) | Многоязычный API |
| H17 | Цепочка внешних API, лимиты | До следующего запроса проверяются права и остаток | [test_paid_truncation_checks_fallback_rights_and_remaining_budget](../tests/test_models.py) | Ключи и бюджет |
| H17 | Параметры HTTPS, лимит запросов | Имитатор принял запрос, отказ обработан | [test_real_transport_request_and_rate_limit_without_network](../tests/test_models.py) | Ключ и квота провайдера |
| H17 | Конкуренция и расход | Один резерв на последний доступный вызов | [test_project_and_shared_caps_are_atomic_across_workers](../tests/test_models.py) | Несколько исполнителей |

Имитатор API проверяет формат и учёт расходов. Не измерены реальная задержка, параллелизм на сервере и совместимость каждого поставщика. В штатной пробе используется один внешний формат OpenAI с фиксированными ответами. Подписка ChatGPT и локальный вывод исключены.

## Выходы и администрирование

H18–H21 используют готовый двуязычный выпуск Atlas и [настройки приёмников](outputs.md). H22–H23 используют [отдельный каталог и синтетическую ленту](../radar/native.py).

| ID | Режим и вход | Офлайн | Тест | Живая проверка требует |
|---|---|---|---|---|
| H18 | Архив и Pages | Локальные файлы и навигация, отзыв доступа | [test_local_files_and_bilingual_site_follow_access](../tests/test_outputs.py) | Целевой сервер, разрешение на публикацию |
| H19 | IMAP и SMTP | Подписка, письмо, отписка, блокировка следующего | [test_mail_commands_only_change_selected_reader](../tests/test_outputs.py) | Отдельный ящик |
| H20 | generic, GET и POST, языки | Фильтр и отказ 429 | [test_webhook_filter_get_and_rate_limit](../tests/test_outputs.py) | Тестовый вебхук |
| H20 | Feishu/Lark, DingTalk, Slack, Discord | Шаблоны, сворачиваемые карточки, Markdown, разбиение, порядок и сбой | [test_webhook_formats_fallback_order_and_failure](../tests/test_outputs.py) | Вебхук каждой платформы |
| H20 | WeCom | Ссылка и файл при превышении 4096 байт | [test_wecom_attachment_and_link_over_4096_bytes](../tests/test_outputs.py) | Вебхук WeCom |
| H21 | WeChat iLink | Вход, первое сообщение, передача и лимит | [test_ilink_requires_login_and_matching_context_and_enforces_budget](../tests/test_outputs.py) | Сессия и тестовый читатель |
| H22 | wizard, CLI, webhook, wechat test | Профиль tech-news, окно 3 ч, два материала, журнал, Markdown, два тестовых адресата | [test_isolated_wizard_run_and_test_recipients](../tests/test_native.py) | Сервер, разрешённые адреса и ключи |
| H23 | stdio, все 13 инструментов и 7 видов ресурсов | Два запуска, по две записи на четырёх стадиях, одна при ограничении и truncated, тестовый вебхук | [test_stdio_pipeline_stages_size_limits_history_and_resources](../tests/test_native.py) | Сервер, разрешённые адреса и ключи |

Полный список фактически вызванных имён и URI выводит `python3 -m radar.native`. Включены проверка конфигурации, fetch, score, filter, enrich, summary, полный проход, список запусков, метаданные, чтение стадий и сводки, метрики, отправка в имитатор. Признак truncated означает неполное чтение. В штатном raw объединение уже выполнено.
