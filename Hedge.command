#!/bin/zsh
set -eu
cd -- "${0:A:h}"
if [[ ! -x .venv/bin/python ]]; then
  if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    print 'Для установки нужен Python 3.11 или новее.'
    exit 1
  fi
  python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import hyperliquid.exchange, websockets.sync.client' 2>/dev/null; then
  print 'Устанавливаю зависимости бота…'
  .venv/bin/python -m pip install -r requirements.txt
fi
print 'Pump.fun Perps  →  Hyperliquid'
print '1   Демо без сети и ключей'
print '2   Открыть настройки .env'
print '3   Проверить подключение'
print '4   Симуляция хеджа · плечо и маржа обоих счетов'
print '5   Торговля с синхронизацией плеча и маржи (с подтверждением)'
read 'mode?Выбери режим [1] > '
case "${mode:-1}" in
  1) action=demo ;;
  2) action=setup ;;
  3) action=check ;;
  4) action=watch ;;
  5) action=live ;;
  *) print 'Неизвестный режим'; exit 1 ;;
esac
.venv/bin/python -m hedge "$action" || result=$?
if [[ "$action" == setup && "${result:-0}" == 0 ]]; then
  /usr/bin/open -e .env
fi
read 'finish?Для выхода нажми Enter '
exit "${result:-0}"
