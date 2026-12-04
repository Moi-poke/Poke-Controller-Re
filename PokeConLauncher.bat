@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

set "DO_SYNC=0"
set "APP_ARGS="
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--sync" (
    set "DO_SYNC=1"
) else (
    if defined APP_ARGS (
        set "APP_ARGS=!APP_ARGS! "%~1""
    ) else (
        set "APP_ARGS="%~1""
    )
)
shift
goto :parse_args
:args_done

if "%DO_SYNC%"=="1" (
    where uv >nul 2>&1
    if errorlevel 1 (
        echo [エラー] uv が見つかりません。pip install "uv>=0.13.5" を実行してください。
        pause
        exit /b 1
    )
    uv sync --frozen
    if errorlevel 1 (
        echo [エラー] uv sync --frozen に失敗しました。
        pause
        exit /b 1
    )
)

if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    where uv >nul 2>&1
    if errorlevel 1 (
        echo [エラー] uv も .venv も見つかりません。
        echo 以下のコマンドで uv を導入してから再実行してください:
        echo   pip install "uv>=0.13.5"
        pause
        exit /b 1
    )
    uv sync --frozen
    if errorlevel 1 (
        echo [エラー] 仮想環境の準備 uv sync --frozen に失敗しました。
        pause
        exit /b 1
    )
)

if exist "%~dp0.venv\Scripts\pythonw.exe" (
    if defined APP_ARGS (
        start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0SerialController\launcher.py" !APP_ARGS!
    ) else (
        start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0SerialController\launcher.py"
    )
    exit /b 0
)

where uv >nul 2>&1
if not errorlevel 1 (
    if defined APP_ARGS (
        uv run --frozen python "%~dp0SerialController\launcher.py" !APP_ARGS!
    ) else (
        uv run --frozen python "%~dp0SerialController\launcher.py"
    )
    exit /b %errorlevel%
)

echo [エラー] ランチャーを起動できませんでした。
pause
exit /b 1
