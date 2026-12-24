@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Tracer verification
cd /d "%~dp0"
set "HERE=%CD%"
set "MODE=verify"
if /i "%~1"=="--demo" set "MODE=demo"

echo.
echo  Tracer one-click verification
echo  =============================
echo  Folder: %HERE%
echo.

where docker >nul 2>&1
if errorlevel 1 (
  set "MSG=Docker is not installed. Install Docker Desktop, start it, then double-click Verify-Tracer.cmd again." & call :finish BLOCKED 2
  exit /b 2
)
docker info >nul 2>&1
if errorlevel 1 (
  set "MSG=Docker is installed but not running. Start Docker Desktop, wait until it says it is running, then try again." & call :finish BLOCKED 2
  exit /b 2
)
docker compose version >nul 2>&1
if errorlevel 1 (
  set "MSG=Docker Compose v2 is missing. Update Docker Desktop, then try again." & call :finish BLOCKED 2
  exit /b 2
)
for /f "usebackq delims=" %%v in (`docker version --format "{{.Server.Version}}" 2^>nul`) do set "TRACER_VERIFY_DOCKER=%%v"
for /f "usebackq delims=" %%v in (`docker compose version --short 2^>nul`) do set "TRACER_VERIFY_COMPOSE=%%v"
for /f "usebackq delims=" %%v in (`docker info --format "{{.MemTotal}}" 2^>nul`) do set "DOCKER_MEM=%%v"
if not defined DOCKER_MEM set "DOCKER_MEM=0"
set "DOCKER_MEM_GB=99"
for /f "usebackq delims=" %%v in (`powershell -NoProfile -NonInteractive -Command "[math]::Floor(!DOCKER_MEM!/1GB)"`) do set "DOCKER_MEM_GB=%%v"
echo  Docker !TRACER_VERIFY_DOCKER!, Compose !TRACER_VERIFY_COMPOSE!, memory for containers: !DOCKER_MEM_GB! GB
if !DOCKER_MEM_GB! LSS 6 (
  set "MSG=Docker has !DOCKER_MEM_GB! GB of memory; 8 GB or more is needed. Raise it in Docker Desktop, Settings, Resources." & call :finish BLOCKED 2
  exit /b 2
)
set "FREE_GB=99"
for /f "usebackq delims=" %%v in (`powershell -NoProfile -NonInteractive -Command "try { [math]::Floor((Get-Location).Drive.Free/1GB) } catch { 99 }"`) do set "FREE_GB=%%v"
echo  Free disk space here: !FREE_GB! GB
if !FREE_GB! LSS 12 (
  set "MSG=Only !FREE_GB! GB free on this drive; about 15 GB is needed for images and the local model." & call :finish BLOCKED 2
  exit /b 2
)

for /f "usebackq delims=" %%v in (`powershell -NoProfile -NonInteractive -Command "(Get-Date).ToString('yyyyMMdd-HHmmss') + '-' + -join ((48..57)+(97..102) | Get-Random -Count 6 | ForEach-Object {[char]$_})"`) do set "TRACER_VERIFY_RUN_ID=%%v"
set "PROJECT=tracer-verify-!TRACER_VERIFY_RUN_ID!"
set "TRACER_VERIFY_RESULTS=%HERE%\Tracer-results"
set "RESULTS=%HERE%\Tracer-results\!TRACER_VERIFY_RUN_ID!"
set "TRACER_VERIFY_LAUNCHER=Verify-Tracer.cmd"
if not exist "%TRACER_VERIFY_RESULTS%" mkdir "%TRACER_VERIFY_RESULTS%"
mkdir "!RESULTS!"

echo  Removing containers left by an earlier interrupted verification, if any ...
for /f "usebackq delims=" %%c in (`docker ps -aq --filter "label=tracer.verify=1"`) do docker rm -f %%c >nul 2>&1
for /f "usebackq delims=" %%n in (`docker network ls -q --filter "label=tracer.verify=1"`) do docker network rm %%n >nul 2>&1
docker volume create tracer-verify-models >nul

set "FILES=-f compose.verify.yaml"
set "TRACER_VERIFY_ACCELERATOR=cpu"
docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:0.40.25@sha256:d77166071334b4e4f1047054cbf9492e444b2d34dcd4b4dea571ef3aeeed896d -L >nul 2>&1
if not errorlevel 1 (
  set "FILES=-f compose.verify.yaml -f compose.verify.gpu.yaml"
  set "TRACER_VERIFY_ACCELERATOR=nvidia-gpu"
)
echo  Acceleration: !TRACER_VERIFY_ACCELERATOR!
echo  Run ID: !TRACER_VERIFY_RUN_ID!
echo.

if "%MODE%"=="demo" goto demo

echo  Building the verifier image (first run downloads several GB; later runs reuse it) ...
set "BUILT=0"
for /l %%a in (1,1,2) do (
  if "!BUILT!"=="0" (
    docker compose -p !PROJECT! !FILES! build > "!RESULTS!\build.log" 2>&1
    if not errorlevel 1 (set "BUILT=1") else (echo  Build attempt %%a failed, see !RESULTS!\build.log)
  )
)
if "!BUILT!"=="0" (
  call :cleanup
  set "MSG=The verifier image could not be built; see !RESULTS!\build.log (network or disk)." & call :finish BLOCKED 2
  exit /b 2
)

echo  Running every check. On a CPU-only PC this takes about 45-90 minutes; with a GPU about 20-30 minutes.
echo  Progress is shown below and saved in !RESULTS!\logs\verifier.log
echo.
docker compose -p !PROJECT! !FILES! run --rm verifier
set "CODE=!ERRORLEVEL!"
call :cleanup

set "STATUS=BLOCKED"
set "REASON=the verifier stopped before writing a result; see !RESULTS!\logs"
if exist "!RESULTS!\RESULT.txt" (
  for /f "usebackq tokens=1,* delims= " %%a in ("!RESULTS!\RESULT.txt") do (
    set "STATUS=%%a"
    set "REASON=%%b"
  )
)
if "!STATUS!"=="PASS" (set "CODE=0") else if "!STATUS!"=="FAIL" (set "CODE=1") else (set "CODE=2")
if exist "!RESULTS!\index.html" start "" "!RESULTS!\index.html"
set "MSG=!REASON!" & call :finish !STATUS! !CODE!
exit /b !CODE!

:demo
netstat -ano | findstr /r /c:"127.0.0.1:8080 .*LISTENING" /c:"0.0.0.0:8080 .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  set "MSG=Port 8080 is already in use on this PC. Close the program using it and try the demo again." & call :finish BLOCKED 2
  exit /b 2
)
docker compose -p !PROJECT! !FILES! build > "!RESULTS!\build.log" 2>&1
if errorlevel 1 (
  set "MSG=The verifier image could not be built; see !RESULTS!\build.log" & call :finish BLOCKED 2
  exit /b 2
)
echo  Starting the demo at http://127.0.0.1:8080 . Close this window or press Ctrl-C to stop it.
start "" "http://127.0.0.1:8080"
docker compose -p !PROJECT! !FILES! run --rm -p 127.0.0.1:8080:8080 -e TRACER_VERIFY_MODE=demo verifier
call :cleanup
exit /b 0

:cleanup
echo  Stopping and removing only the containers and network of run !TRACER_VERIFY_RUN_ID! (the model cache is kept) ...
docker compose -p !PROJECT! !FILES! down -v --remove-orphans >nul 2>&1
exit /b 0

:finish
echo.
echo  ============================================================
echo   RESULT: %~1
echo   !MSG!
echo  ============================================================
if defined RESULTS (
  echo   Results folder : !RESULTS!
  if exist "!RESULTS!\index.html" echo   Dashboard      : !RESULTS!\index.html
  if exist "!RESULTS!\Tracer-final-evidence.zip" echo   Evidence ZIP   : !RESULTS!\Tracer-final-evidence.zip
)
echo.
if not defined TRACER_VERIFY_NO_PAUSE pause
exit /b %~2
