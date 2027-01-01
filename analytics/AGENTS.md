# Работа с analytics

Аналитика запускается отдельно от торгового бота. Для расчётов достаточно публичных данных или локальной копии базы. Запуск, конфигурация, значения показателей и ограничения описаны в [README](README.md). Команды ниже выполняются из корня `pf_scm`.

## Путь данных

1. [collector.py](collector.py) читает REST и WebSocket. [events.py](events.py) разбирает события и задаёт их идентификаторы. [runtime.py](runtime.py) управляет сбором и остановкой. [live.py](live.py) хранит последние снимки и буфер исполнений.
2. [sync.publish](sync.py) сохраняет журнал, пересчитывает связи и публикует результат одной транзакцией. Только полная синхронизация двигает границу загрузки. Снимки маржи из потока сохраняются и между синхронизациями.
3. [database.journal](database/records.py) читает исходные записи. [matcher.build](matcher/__init__.py) без сети и SQL восстанавливает `book` с исполнениями, ценами, позициями и распределением общего хеджа.
4. [database.load_book](database/__init__.py) читает кэш или пересчитывает его из журнала при несовпадении `book_settings`. [calculator.report](calculator/__init__.py) формирует сводку из `book` для [CLI](__main__.py) и [HTTP](server.py).
5. Текущая сверка идёт отдельно через [balance.compare](balance.py). При свежих снимках HTTP использует текущие цены оценки. CLI берёт сохранённые цены. Для точного сравнения отчётов используйте одну копию базы офлайн.
6. [expenses.poll](expenses/__init__.py) обновляет сетевые расходы и депозиты до последней отметки журнала параллельно с торговым сборщиком. После прохода он увеличивает `expenseRevision` и ждёт 120 секунд. CLI `sync` вызывает `expenses.refresh` и `deposits.refresh` по одному разу после торговой синхронизации. CLI `report` и сервер `--offline` используют только SQLite. [expenses.attach](expenses/report.py) добавляет расходы к готовому отчёту, сохраняя исходные торговые показатели.

## Где менять поведение

| Задача | Реализация | Тесты |
|---|---|---|
| Счета, группы, совместимость `call_leader` | [config.py](config.py) | [группы](tests/test_call_groups.py), [старый конфиг и кэш](tests/test_replay.py) |
| Перезапуск, дедупликация, обновления | [sync.py](sync.py), [схема](database/schema.sql), [соединение и копии](database/core.py), [события](database/records.py) | [перезапуск](tests/test_analytics.py), [фоновые задачи](tests/test_runtime.py) |
| Позиции сейчас, цена ликвидации по тикеру, граница запуска | [live.py](live.py), [balance.py](balance.py), [session.py](session.py) | [снимки](tests/test_live.py), [сверка с запуска](tests/test_netting.py) |
| Торговый баланс, USDC на Solana и общий остаток | [балансы счетов](balance.py), [Solana](solana_balances.py), [сводка](frontend/balances.js) | [счета](tests/test_account_balances.py), [Solana](tests/test_solana_balances.py), [сводка](frontend/balances.test.js) |
| Риск кросс-маржи Hyper в USDC | [снимки](risk_feed.py), [расчёт](risk.py), [стресс-тест](stress.py), [панель](frontend/risk.jsx) | [поток](tests/test_risk_feed.py), [залог](tests/test_risk.py), [сценарии](tests/test_stress.py) |
| Плечо, маржа, сортировка и пробелы истории | [снимки в БД](database/positions.py), [подготовка журнала](matcher/journal.py), [маржа](margins.py) | [маржа](tests/test_margin_history.py), [журнал](tests/test_journal.py) |
| Общий хедж, зачёт, распределение объёмов и выплат | [netting.py](matcher/netting.py), [allocation.py](matcher/allocation.py) | [сценарии хеджа](tests/test_netting.py) |
| Поздние входы с нуля | [late_entries.py](matcher/late_entries.py) после обычных связей и зачёта, до проверки поздних закрытий | [NEAR, ZEC и неоднозначные случаи](tests/test_late_entries.py) |
| Поздние и ручные закрытия | [ключи связей](database/links.py), [проверка и распределение](matcher/late_closes.py) | [ручные связи](tests/test_manual_closes.py) |
| Перенос хеджа, взаимозачёт выходов и корректировка остатка | [сохранение пар](database/links.py), [сверка](matcher/reconciliation.py) | [пересчёт](tests/test_reconciliation.py), [проверка связей](tests/test_reconciliation_validation.py) |
| PnL, расходы, счета и детализация | [accounting.py](calculator/accounting.py), [positions.py](calculator/positions.py) | [прибыли и убытки](tests/test_losses.py), [реальные исполнения](tests/test_analytics.py) |
| Бридж, переводы, газ, курсы и итог после затрат | [HyperCore](expenses/core.py), [Solana](expenses/solana.py), [HyperEVM](expenses/evm.py), [курсы](network_prices.py), [журнал](expenses/storage.py), [сверка](expenses/report.py) | [итоги и повторы](tests/test_expense_report.py), [Solana](tests/test_solana_expenses.py), [HyperEVM](tests/test_evm_expenses.py), [курсы](tests/test_network_prices.py) |
| Внешние депозиты | [загрузка и сводка](deposits/__init__.py), [правила отбора](deposits/classify.py), [панель](frontend/deposits.jsx) | [настройки](tests/test_deposit_config.py), [переводы](tests/test_deposit_classify.py), [загрузка и повторы](tests/test_deposits.py) |
| Входы по коллам, итоги позиций и Tail Vol. | [calls.py](calculator/calls.py) | [входы](tests/test_calls.py), [сверка](tests/test_call_comparison.py), [группы](tests/test_call_groups.py) |
| Фильтры отдельных событий, страницы и CSV | [history.py](calculator/history.py), [снимки маржи](database/positions.py) | [история](tests/test_history.py) |

## Что важно сохранить

- Стабильный идентификатор счёта — сеть и адрес в нижнем регистре. `cfg.scope` учитывает порядок своих адресов. Имена, группы и параметры сопоставления проверяются в `book_settings`. Если ранее сохранённый `book` после изменения алгоритма должен пересчитываться, обновите `REPORT_VERSION` в [matcher](matcher/__init__.py).
- REST подтверждает запись `_streamed` по ключу `wallet, time, coin, tid, oid, side`. Несколько исполнений одного ордера допустимы. Ключ снимка маржи — `wallet, coin, time, dex`.
- `expense_receipts` использует ключ `network, chain, address, tx`. В HyperCore `tx` включает хеш и nonce. У каждой сети и адреса своя граница в `expense_checks` с перекрытием 15 минут. Ошибка сохраняет предыдущую успешную границу. Пропущенные курсы запрашиваются повторно. Эти записи независимы от `sync_state`, счётчиков `added` и кэша торговых позиций.
- Для Pump Bridge нужна единственная пара в обоих направлениях. В [pairs](expenses/report.py) разница между временем зачисления и списания должна лежать в пределах от −3 до 10 секунд включительно. При расширении окна повторные переводы одной суммы могут стать неоднозначными. Активация входит в разницу отправленных и полученных USDC. Газ списывается у плательщика, в том числе за неуспешную транзакцию. Источники и границы расчёта описаны в [README](README.md#сетевые-расходы).
- Финансовые вычисления используют `Decimal`. При делении исполнения сохраняйте точный остаток. `check_allocations` проверяет объёмы, комиссии, фандинг и взаимозачёты перед публикацией. Отсутствующее значение и ноль различаются.
- `database.link_close(path, cfg, source, coin, source_tid, hedge_tid)` записывает одну пару свободных встречных исполнений одинакового объёма. Выход источника должен быть полным, исполнение Hyper должно закрыть остаток его доли. Автоматические связи имеют приоритет. Каждый пересчёт заново проверяет ручные пары.
- Для нескольких позиций после сбоя есть `database.reconcile(path, cfg, coin, hedge_tid, offsets)`. В `offsets` передаются пары `((имя, tid), (имя, tid))` от раннего выхода к повторному входу или встречному выходу. Записи в `reconciliation_offsets` привязаны к полным ключам исполнений. Вся группа проверяется до применения. Единственный остаток должен точно соответствовать встречному исполнению Hyper. Повторный вызов с теми же парами безопасен. См. [взаимозачёт выходов](tests/test_reconciliation.py) и [перезаход меньшего размера](tests/test_reentry.py). Во втором случае нужны все части одного закрывающего ордера в одну миллисекунду. Распределите пары так, чтобы остаток был у одного исполнения выхода. У новой позиции `previousCorrection` даёт только ссылочные данные, в суммы входит реальная сделка старой позиции.
- У полностью сверенной позиции `status=RECONCILED`, у расчётного переноса `offsets[].carry=true`, у реального исполнения для выравнивания `pairs[].reconciliation=true`. Последующие доборы и выходы сопоставляются обычным способом. При частичном покрытии новой сделки сохраняется признак `reconciled` наряду со статусом `PARTIAL`.

## Запросы панели

Время задаётся в миллисекундах UTC, интервал `[since, until)`. В [server.py](server.py) три локальных маршрута.

- `GET /api/status` возвращает состояние сборщика, `asof` и `live`. Для поиска расхождения проверьте `live.fresh` и `live.rows[].delta`. В `live.accounts` торговый баланс и занятая маржа имеют независимые отметки времени и свежести. Поле `live.accounts[].positionsFresh` показывает свежесть позиций даже при неизвестной марже. Сумма занятой маржи Pump.fun и Hyper лежит в `live.totalMargin`. В `live.rows[].legs[].notionalUsd` хранится текущая стоимость каждой позиции. Расстояние до ликвидации находится в `hedgeLiquidation.distancePct`, когда доступна цена.
  В `live.accounts[]` поле `balance` хранит торговый баланс. Поля `solanaAddress`, `solanaBalance`, `solanaTime` и `solanaFresh` задают кошелёк Solana, сумму, время получения и свежесть снимка. На mainnet [read_balance](solana_balances.py) суммирует USDC от Circle по всем токен-счетам владельца независимо от `expenses_from` и `network_expenses`. При ошибке или повторе слота сохраняется последняя сумма с `solanaFresh=false`. Этот остаток исключён из торгового PnL, расходов, хеджа и обеспечения для расчёта риска.
  Поле `live.hedgeRisk` показывает [риск счёта Hyper](README.md#риск-ликвидации-на-hyper) независимо от свежести Pump.fun. Срок снимков — 12 секунд. Источники — [подписки](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions) `allDexsClearinghouseState`, `spotState` и резервный REST. Для Unified суммируйте `crossMaintenanceMarginUsed` по всем рынкам с залогом USDC. Из `total` USDC вычитайте только `marginUsed` изолированных позиций этих рынков. Для Standard берите `crossMarginSummary.accountValue` и `crossMaintenanceMarginUsed` основного рынка. В режиме Portfolio Margin оценка недоступна. При отсутствии или расхождении таблиц маржи возможны `status=ok` и `scenarios=null`.
- `GET /api/report` принимает `source, coin, since, until, bot_start`. Показатели по всем сделкам лежат в `all`, полные зеркала в `mirrored`, `opened` и `closed`. Ручные выплаты из `[[call_rewards]]` и результат с ними лежат в `rewards`. Привязка по началу позиции описана в [rewards.py](calculator/rewards.py). В `calls.bySignal[]` лежат интервалы коллеров по каждому открытию, сводки `same` и `opposite` и разбивка `wallets[]`. Для разворотов учитывается только новая позиция. Связь со строками `calls.rows[]` по полю `signal`. В `calls.groups[]` у архивных групп есть поле `until`. Счётчик `signals` включает только коллы с входами, при просмотре всех счетов в `bySignal` видны и нулевые. При нескольких действующих группах верхние `calls.leader` и `calls.comparison` равны `null`. CLI `sync` и `report` опускают строки входов и сверки в JSON.
  Поле `activeCallMargins` в `GET /api/report` суммирует маржу входов и доборов своих тейлеров в обе стороны за всё время действующих коллов без фильтров отчёта. В `activeCallMargins.byCoin` лежит разбивка по тикерам. Закрытие позиции тейлером сохраняет его вклад до окончания колла.
  Поле `expenses` доступно на mainnet с `expenses_from` без фильтра тикера. Фильтры выбирают сетевые события по счёту и времени операции. `expenses.total` содержит сетевые расходы, `totalFees` также включает торговые комиссии, `totalCosts` вычитает фандинг. `expenses.net` и `expenses.netWithRewardsUsd` учитывают сеть, `all.net` и `rewards.netWithRewardsUsd` сохраняют прежние значения. Проверяйте `partial`, `through`, `pending`, `accounts[].issues` и `skipped`. В CLI опускается детализация `expenses.rows`.
  В объекте `deposits` поля `amount`, `count` и `accounts[].rows` относятся только к внешним поступлениям без фильтров отчёта. Перевод между двумя учтёнными счетами попадает в `transfers` один раз по записи получателя. В `accounts[].netAmount` к внешним депозитам добавляем `transferDelta`. По группе сумма поправок равна нулю. Журналы `deposit-v1:core` и `deposit-v1:solana` используют отдельные границы в `expense_checks`. Проверку отправителя выполняйте при построении отчёта по текущему составу своих кошельков, включая исключённые из депозитов. До первой полной загрузки отличайте `null` от подтверждённого нуля.
- `GET /api/history` принимает `kind` (`fills`, `funding`, `orders`, `margins`), `wallet, coin, since, until, page`. На странице 50 строк, `export=true` отдаёт весь отфильтрованный CSV.

## React и Material UI

- [main.jsx](frontend/main.jsx) переключает вкладки. «Обзор» и «Коллы и тикеры» (`#results`) используют общие [фильтры отчёта](frontend/filters.jsx). «История» фильтрует события, а «Счета и позиции» (`#accounts`) всегда показывает все свои счета. [queries.js](frontend/queries.js) формирует параметры, [api.js](frontend/api.js) отвечает за обновления.
- Пока идёт запрос, [api.js](frontend/api.js) сохраняет предыдущий ответ с его URL и фильтрами. Новая версия для того же URL ждёт завершения запроса. Для другой выборки прежний запрос отменяется. Изменение `expenseRevision` в `/api/status` обновляет отчёт даже при прежнем `asof`. Для тестов см. [параметры запросов](frontend/queries.test.js).
- [snapshots.js](frontend/snapshots.js) проверяет состав счетов, удерживает таблицу счетов целиком и отдельно последнюю оценку риска. [balances.js](frontend/balances.js) объединяет свежие позиции со сверкой запуска и маржой действующих коллов. Показывайте время устаревшего снимка. Подтверждённое закрытие заменяет прежнюю позицию. При смене `scope` сбрасывайте сохранённые ответы. См. [тесты снимков](frontend/snapshots.test.js) и [балансов](frontend/balances.test.js).
- В [balances.js](frontend/balances.js) общий баланс складывается из торгового баланса и USDC на Solana. Доля = маржа / общий баланс, остаток = общий баланс − маржа. Без привязки используйте только торговый баланс. Для привязанного адреса различайте первый ответ с нулём и отсутствие данных. При сбое сохраняйте последнюю сумму с предупреждением.
- [summary.jsx](frontend/summary.jsx) показывает метрики, расходы и награды. [expenses.jsx](frontend/expenses.jsx) раскрывает расходы по счетам и транзакциям. [calls.jsx](frontend/calls.jsx) показывает вклад тейлеров по каждому коллу. [live.jsx](frontend/live.jsx) выводит текущий баланс, [session.jsx](frontend/session.jsx) хранит время запуска и показывает сверку.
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
