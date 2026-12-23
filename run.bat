@echo off
rem Gold / NQ dealer map: double-click after downloading the Barchart CSVs.
cd /d "%~dp0"
echo.
set MKT=
set /p MKT=Market - type G for gold or N for NQ, then Enter: 
if /i "%MKT%"=="N" (set MARKET=nq& set SYM=NAS100) else (set MARKET=gold& set SYM=XAUUSD)
set SPOT=
set /p SPOT=%SYM% price on FastBull right now (press Enter to skip): 
if "%SPOT%"=="" (
    python goldmap.py --downloads --market %MARKET%
) else (
    python goldmap.py --downloads --market %MARKET% --spot %SPOT%
)
echo.
pause
