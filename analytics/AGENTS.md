# Работа с analytics

Аналитика запускается отдельно от торгового бота. Для расчётов достаточно публичных данных или локальной копии базы. Запуск, конфигурация, значения показателей и ограничения описаны в [README](README.md). Команды ниже выполняются из корня `pf_scm`.

## Путь данных

1. [collector.py](collector.py) читает REST и WebSocket. [events.py](events.py) разбирает события и задаёт их идентификаторы. [runtime.py](runtime.py) управляет сбором и остановкой. [live.py](live.py) хранит последние снимки и буфер исполнений.
2. [sync.publish](sync.py) сохраняет журнал, пересчитывает связи и публикует результат одной транзакцией. Только полная синхронизация двигает границу загрузки. Снимки маржи из потока сохраняются и между синхронизациями.
3. [database.journal](database/records.py) читает исходные записи. [matcher.build](matcher/__init__.py) без сети и SQL восстанавливает `book` с исполнениями, ценами, позициями и распределением общего хеджа.
4. [database.load_book](database/__init__.py) читает кэш или пересчитывает его из журнала при несовпадении `book_settings`. [calculator.report](calculator/__init__.py) формирует сводку из `book` для [CLI](__main__.py) и [HTTP](server.py).
5. Текущая сверка идёт отдельно через [balance.compare](balance.py). При свежих снимках HTTP использует текущие цены оценки. CLI берёт сохранённые цены. Для точного сравнения отчётов используйте одну копию базы офлайн.

## Где менять поведение

| Задача | Реализация | Тесты |
|---|---|---|
| Счета, группы, совместимость `call_leader` | [config.py](config.py) | [группы](tests/test_call_groups.py), [старый конфиг и кэш](tests/test_replay.py) |
| Перезапуск, дедупликация, обновления | [sync.py](sync.py), [схема](database/schema.sql), [соединение и копии](database/core.py), [события](database/records.py) | [перезапуск](tests/test_analytics.py), [фоновые задачи](tests/test_runtime.py) |
| Позиции сейчас, ликвидация, граница запуска | [live.py](live.py), [balance.py](balance.py), [session.py](session.py) | [снимки](tests/test_live.py), [сверка с запуска](tests/test_netting.py) |
| Плечо, маржа, сортировка и пробелы истории | [снимки в БД](database/positions.py), [подготовка журнала](matcher/journal.py), [маржа](margins.py) | [маржа](tests/test_margin_history.py), [журнал](tests/test_journal.py) |
| Общий хедж, зачёт, распределение объёмов и выплат | [netting.py](matcher/netting.py), [allocation.py](matcher/allocation.py) | [сценарии хеджа](tests/test_netting.py) |
| Поздние входы с нуля | [late_entries.py](matcher/late_entries.py) после обычных связей и зачёта, до проверки поздних закрытий | [NEAR, ZEC и неоднозначные случаи](tests/test_late_entries.py) |
| Поздние и ручные закрытия | [ключи связей](database/links.py), [проверка и распределение](matcher/late_closes.py) | [ручные связи](tests/test_manual_closes.py) |
| Перенос хеджа, взаимозачёт выходов и корректировка остатка | [сохранение пар](database/links.py), [сверка](matcher/reconciliation.py) | [пересчёт](tests/test_reconciliation.py), [проверка связей](tests/test_reconciliation_validation.py) |
| PnL, расходы, счета и детализация | [accounting.py](calculator/accounting.py), [positions.py](calculator/positions.py) | [прибыли и убытки](tests/test_losses.py), [реальные исполнения](tests/test_analytics.py) |
| Входы по коллам, итоги позиций и Tail Vol. | [calls.py](calculator/calls.py) | [входы](tests/test_calls.py), [сверка](tests/test_call_comparison.py), [группы](tests/test_call_groups.py) |
| Фильтры отдельных событий, страницы и CSV | [history.py](calculator/history.py), [снимки маржи](database/positions.py) | [история](tests/test_history.py) |

## Что важно сохранить

- Стабильный идентификатор счёта — сеть и адрес в нижнем регистре. `cfg.scope` учитывает порядок своих адресов. Имена, группы и параметры сопоставления проверяются в `book_settings`. Если ранее сохранённый `book` после изменения алгоритма должен пересчитываться, обновите `REPORT_VERSION` в [matcher](matcher/__init__.py).
- REST подтверждает запись `_streamed` по ключу `wallet, time, coin, tid, oid, side`. Несколько исполнений одного ордера допустимы. Ключ снимка маржи — `wallet, coin, time, dex`.
- Финансовые вычисления используют `Decimal`. При делении исполнения сохраняйте точный остаток. `check_allocations` проверяет объёмы, комиссии, фандинг и взаимозачёты перед публикацией. Отсутствующее значение и ноль различаются.
- `database.link_close(path, cfg, source, coin, source_tid, hedge_tid)` записывает одну пару свободных встречных исполнений одинакового объёма. Выход источника должен быть полным, исполнение Hyper должно закрыть остаток его доли. Автоматические связи имеют приоритет. Каждый пересчёт заново проверяет ручные пары.
- Для нескольких позиций после сбоя есть `database.reconcile(path, cfg, coin, hedge_tid, offsets)`. В `offsets` передаются пары `((имя, tid), (имя, tid))` от раннего выхода к повторному входу или встречному выходу. Записи в `reconciliation_offsets` привязаны к полным ключам исполнений. Вся группа проверяется до применения. Единственный остаток должен точно соответствовать встречному исполнению Hyper. Повторный вызов с теми же парами безопасен. См. [взаимозачёт выходов](tests/test_reconciliation.py) и [перезаход меньшего размера](tests/test_reentry.py). Во втором случае нужны все части одного закрывающего ордера в одну миллисекунду. Распределите пары так, чтобы остаток был у одного исполнения выхода. У новой позиции `previousCorrection` даёт только ссылочные данные, в суммы входит реальная сделка старой позиции.
- У полностью сверенной позиции `status=RECONCILED`, у расчётного переноса `offsets[].carry=true`, у реального исполнения для выравнивания `pairs[].reconciliation=true`. Последующие доборы и выходы сопоставляются обычным способом. При частичном покрытии новой сделки сохраняется признак `reconciled` наряду со статусом `PARTIAL`.

## Запросы панели

Время задаётся в миллисекундах UTC, интервал `[since, until)`. В [server.py](server.py) три локальных маршрута.

- `GET /api/status` возвращает состояние сборщика, `asof` и `live`. Для поиска расхождения проверьте `live.fresh` и `live.rows[].delta`. В `live.accounts` баланс USDC и занятая маржа имеют независимые отметки времени и свежести. Поле `live.accounts[].positionsFresh` показывает свежесть позиций даже при неизвестной марже. В `live.rows[].legs[].notionalUsd` хранится текущая стоимость каждой позиции. Расстояние до ликвидации находится в `hedgeLiquidation.distancePct`, когда доступна цена.
- `GET /api/report` принимает `source, coin, since, until, bot_start`. Показатели по всем сделкам лежат в `all`, полные зеркала в `mirrored`, `opened` и `closed`. Ручные выплаты из `[[call_rewards]]` и результат с ними лежат в `rewards`. Привязка по началу позиции описана в [rewards.py](calculator/rewards.py). В `calls.bySignal[]` лежат интервалы коллеров по каждому открытию, сводки `same` и `opposite` и разбивка `wallets[]`. Для разворотов учитывается только новая позиция. Связь со строками `calls.rows[]` по полю `signal`. В `calls.groups[]` у архивных групп есть поле `until`. Счётчик `signals` включает только коллы с входами, при просмотре всех счетов в `bySignal` видны и нулевые. При нескольких действующих группах верхние `calls.leader` и `calls.comparison` равны `null`. CLI `sync` и `report` опускают строки входов и сверки в JSON.
- `GET /api/history` принимает `kind` (`fills`, `funding`, `orders`, `margins`), `wallet, coin, since, until, page`. На странице 50 строк, `export=true` отдаёт весь отфильтрованный CSV.

## React и Material UI

- [main.jsx](frontend/main.jsx) объединяет вкладки и [фильтры](frontend/filters.jsx). [queries.js](frontend/queries.js) формирует параметры, [api.js](frontend/api.js) отвечает за обновления.
- [summary.jsx](frontend/summary.jsx) показывает метрики, расходы и награды. [calls.jsx](frontend/calls.jsx) показывает вклад тейлеров по каждому коллу. [balances.js](frontend/balances.js) готовит текущие позиции и балансы по всем собственным адресам без фильтров, а также единый статус хеджа по тикеру. [live.jsx](frontend/live.jsx) выводит текущий баланс, [session.jsx](frontend/session.jsx) хранит время запуска и показывает сверку.
- [Группировка позиций](frontend/positions/view.js) отделена от [таблицы](frontend/positions/index.jsx), [статусов](frontend/positions/state.jsx) и [деталей](frontend/positions/details.jsx). В открытой и закрытой выборках таблицы используйте `sourceEnd` в Python и JS. `end` относится к расчётной паре с хеджем и сохраняется для расчёта PnL. Поля `openNotionalUsd`, `openSize` и `size` разделяют стоимость остатка, количество и входы с доборами.
- [Счета](frontend/wallets.jsx), [история](frontend/ledger.jsx), [исполнения](frontend/fills.jsx) и [маржа](frontend/margin.jsx) используют [общие компоненты](frontend/parts.jsx) и [форматирование](frontend/format.js). Стили лежат в [static/style.css](static/style.css).

## Проверка

Python-тесты работают без сети на временных базах. На macOS и Linux замените путь к Python на `analytics/.venv/bin/python` и используйте `-s analytics/tests`.

```powershell
.\analytics\.venv\Scripts\python.exe -B -m unittest discover -s analytics\tests -v
```

Для нового сценария используйте [Exchange](tests/fixtures.py) с `fill` и `fund`. Для проверки перезапуска повторите синхронизацию с теми же событиями. Итоги должны совпасть, счётчики `added` остаться нулевыми. Для проверки на реальных данных передайте копию через `.\analytics\run.cmd report --db ПУТЬ_К_КОПИИ` и сравните результат до и после правок.

После изменения React запустите тесты и [сборку](frontend/build.mjs). `npm ci` нужен при первой установке или изменении файла зависимостей. Сборка обновляет поставляемый `static/app.js`, шрифты и `static/notices.txt`. После неё обновите страницу.

```powershell
Set-Location analytics\frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
```
