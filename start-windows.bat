@echo off
setlocal
cd /d "%~dp0"
set PORT=7438
set "DEBUG_MODE=0"

if not "%~2"=="" (
    echo Usage: start-windows.bat [--debug]
    exit /b 2
)
if not "%~1"=="" (
    if /I "%~1"=="--debug" (
        set "DEBUG_MODE=1"
    ) else (
        echo Usage: start-windows.bat [--debug]
        exit /b 2
    )
)

set "CONDA_PREFIX="
set "CONDA_DEFAULT_ENV="
set "CONDA_PROMPT_MODIFIER="
set "CONDA_PYTHON_EXE="
set "CONDA_SHLVL="

if not exist ".venv\Scripts\python.exe" (
    echo Run setup-windows.bat first.
    exit /b 1
)

for /f "tokens=5" %%p in ('netstat -ano 2^>nul ^| findstr ":%PORT% " ^| findstr "LISTENING"') do (
    echo Port %PORT% is already in use by PID %%p. Stop it and retry.
    exit /b 1
)

echo . Verifying environment...
uv run --locked --no-sync python -m web.env_check --backend cuda || exit /b 1

if "%DEBUG_MODE%"=="1" (
    set "PLOTTER_DEBUG_ACTIONS=1"
    set "PLOTTER_LOG_LEVEL=DEBUG"
    set "PLOTTER_LOG_FILE=1"
    echo.
    echo . Debug recording enabled
    echo     Actions: %USERPROFILE%\.plotterforge\logs\debug-actions-*.jsonl
    echo     Server:  %USERPROFILE%\.plotterforge\logs\plotter.log
)

echo.
echo . Starting PlotterForge (CUDA)...
echo     Local:  http://localhost:%PORT%
echo   (Press Ctrl+C to stop.)
echo.

uv run --locked --no-sync python -m web.server
