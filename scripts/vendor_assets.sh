#!/bin/sh
# Завантажує HTMX у app/web/static/vendor (потрібен інтернет). Без нього сайт працює як звичайні форми.
set -e
cd "$(dirname "$0")/../app/web/static/vendor"
curl -fsSL https://cdn.jsdelivr.net/npm/htmx.org@2.0.4/dist/htmx.min.js -o htmx.min.js
echo "ok: htmx 2.0.4"
