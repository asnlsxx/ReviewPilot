@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=."
set "PYTHONUTF8=1"
set "LITELLM_LOCAL_MODEL_COST_MAP=True"
set "npm_config_update_notifier=false"
if not defined TIKTOKEN_CACHE_DIR if exist "..\.tools\tiktoken\" for %%I in ("..\.tools\tiktoken") do set "TIKTOKEN_CACHE_DIR=%%~fI"

if not exist ".venv\Scripts\python.exe" goto missing_python
if not "%~2"=="" goto usage
set "RP_PORT=%~1"
if not defined RP_PORT set "RP_PORT=8765"
".venv\Scripts\python.exe" -c "import os,re,sys; p=os.environ['RP_PORT']; sys.exit(0 if re.fullmatch('[1-9][0-9]{0,4}',p) and int(p)<=65535 else 2)"
if errorlevel 3 goto missing_python
if errorlevel 2 goto usage
if errorlevel 1 goto missing_python
where.exe npm.cmd >nul 2>&1
if errorlevel 1 goto missing_node

if not exist "web\node_modules\.bin\vite.cmd" goto install
if not exist "web\node_modules\.bin\tsc.cmd" goto install
call npm.cmd --prefix web ls --offline --depth=0 --include=dev --loglevel=silent >nul 2>&1
if not errorlevel 1 goto build

:install
echo [ReviewPilot] Installing missing web dependencies from package-lock.json...
call npm.cmd --prefix web ci --include=dev --prefer-offline --no-fund --no-audit
if errorlevel 1 goto failed

:build
echo [ReviewPilot] Checking types and building the workbench...
call npm.cmd --prefix web run build
if errorlevel 1 goto failed
if not exist "web\dist\index.html" goto failed
echo [ReviewPilot] Open http://127.0.0.1:%RP_PORT% after startup. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn pr_agent.reviewpilot.api:app --host 127.0.0.1 --port %RP_PORT% --workers 1 --no-proxy-headers
set "RP_RESULT=%ERRORLEVEL%"
popd
exit /b %RP_RESULT%

:usage
echo Usage: start-reviewpilot.cmd [port from 1 to 65535]
popd
exit /b 2
:missing_python
echo [ReviewPilot] Set up .venv with Python 3.12 and uv sync --locked. See design\setup.md.
goto failed
:missing_node
echo [ReviewPilot] Install Node.js 22.14 or later with npm.cmd on PATH.
:failed
popd
exit /b 1
