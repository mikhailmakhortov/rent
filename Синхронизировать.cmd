@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist data mkdir data
set PYTHONIOENCODING=utf-8
py -3 -m rent_accounting.cli sync > data\sync-console.log 2>&1
