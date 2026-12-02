#!/bin/bash
cd "$(dirname "$0")" || exit 1
export PYTHONIOENCODING=utf-8
uv run mojioko run
echo ""
uv run mojioko speakers
echo ""
read -p "Enterキーで閉じます..."
