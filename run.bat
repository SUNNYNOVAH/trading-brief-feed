@echo off
rem Gold / NQ dealer map: double-click after downloading the Barchart CSVs.
cd /d "%~dp0"
echo.
set MKT=
set /p MKT=Market - type G for gold, E for ES or N for NQ, then Enter: 
if /i "%MKT%"=="E" (
    rem ES is traded on Tradovate futures: the level is the strike itself, no gap
    python goldmap.py --downloads --market es --gap 0
    echo.
    pause
    exit /b
)
if /i "%MKT%"=="N" (
    rem NQ is traded on Tradovate futures: the level is the strike itself, no gap
    python goldmap.py --downloads --market nq --gap 0
    echo.
    pause
    exit /b
)
set MARKET=gold& set SYM=XAUUSD
set SPOT=
set /p SPOT=%SYM% price on FastBull right now (press Enter to skip): 
if "%SPOT%"=="" (
    python goldmap.py --downloads --market %MARKET%
) else (
    python goldmap.py --downloads --market %MARKET% --spot %SPOT%
)
echo.
pause
