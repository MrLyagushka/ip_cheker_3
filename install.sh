#!/usr/bin/env bash
# Создание db/ и схемы SQLite (идемпотентно).
set -euo pipefail
cd "$(dirname "$0")"

mkdir -p db logs

PY=python3
command -v python3 >/dev/null 2>&1 || PY=python

"$PY" -c "from utils.db import init_db; init_db()"
echo "Схема БД создана: db/users.db, db/monitor.db"
