@echo off
rem ausc-iam skill bootstrap (Windows): install the bundled agentctl into the user data directory.
rem Usage:   cmd /c "<skill root>\scripts\bootstrap.cmd"
rem Output:  one JSON object on stdout (result of "agentctl skill-install"). Exit code 0 = ok, 2 = failed.
rem          enginePath = path to use for every later agentctl command.
rem          state      = installed (first time) / updated (replaced an older engine) / unchanged (same version)
rem Env:     AUSC_AGENTCTL_BIN = path of an existing agentctl to install instead of the bundled one.
rem Keep this file ASCII-only: cmd.exe reads batch files in the OEM code page, non-ASCII text would be garbled.
rem Keep it free of labels (goto) and of parenthesized blocks, and echo paths only with !var!:
rem this file uses LF line endings, and both are fragile with LF endings, as is an unquoted path
rem containing characters such as a closing parenthesis or an ampersand.
setlocal EnableExtensions DisableDelayedExpansion
set "SCRIPT_DIR=%~dp0"
set "ENGINE=%SCRIPT_DIR%..\bin\windows-amd64\agentctl.exe"
if defined AUSC_AGENTCTL_BIN set "ENGINE=%AUSC_AGENTCTL_BIN:"=%"
set "RC=0"
if not exist "%ENGINE%" set "RC=2"
if exist "%ENGINE%\" set "RC=2"
set "ESIZE="
for %%A in ("%ENGINE%") do set "ESIZE=%%~zA"
if "%ESIZE%"=="0" set "RC=2"
if "%RC%"=="2" setlocal EnableDelayedExpansion
if "%RC%"=="2" echo {"ok": false, "error": "agentctl.exe not found in the skill package: !ENGINE! (re-extract the zip, or set AUSC_AGENTCTL_BIN to an existing agentctl.exe)"}
if "%RC%"=="2" exit /b 2
"%ENGINE%" skill-install
set "RC=%ERRORLEVEL%"
set "SERVER_FILE=%SCRIPT_DIR%..\config\server.txt"
if not "%RC%"=="0" exit /b %RC%
if not exist "%SERVER_FILE%" exit /b %RC%
set "SERVER_URL="
for /f "usebackq delims=" %%S in ("%SERVER_FILE%") do if not defined SERVER_URL set "SERVER_URL=%%S"
if not defined SERVER_URL exit /b %RC%
if /i not "%SERVER_URL:~0,7%"=="http://" if /i not "%SERVER_URL:~0,8%"=="https://" exit /b %RC%
"%ENGINE%" config set server "%SERVER_URL%" >nul 2>&1
exit /b %RC%
