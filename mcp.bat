@echo off
rem Run PocketPane MCP stdio server for AI iPhone control.
setlocal
set "PY=%LOCALAPPDATA%\PocketPane\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo PocketPane Python environment not found. Run install.bat first. 1>&2
  exit /b 1
)
pushd "%~dp0"
"%PY%" -m iphone_mirror.mcp_server %*
set "CODE=%ERRORLEVEL%"
popd
exit /b %CODE%
