@echo off
cd /d "%~dp0"
set RENT_ACCOUNTING_HOME=%~dp0
if not exist data mkdir data
if exist "%LOCALAPPDATA%\Programs\RentAccounting\RentAccounting.exe" (
    start "" "%LOCALAPPDATA%\Programs\RentAccounting\RentAccounting.exe"
) else (
    start "" "C:\Windows\pyw.exe" -3 "%~dp0rent_accounting.pyw"
)
