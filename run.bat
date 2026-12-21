@echo off
rem Gold dealer map: double-click after downloading the Barchart CSVs.
cd /d "%~dp0"
echo.
set SPOT=
set /p SPOT=XAUUSD price on FastBull right now (press Enter to skip): 
if "%SPOT%"=="" (
    python goldmap.py --downloads
) else (
    python goldmap.py --downloads --spot %SPOT%
)
echo.
pause
