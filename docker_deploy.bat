@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ==========================================
echo  gpc_bot: обновление и запуск в Docker
echo ==========================================

set "GIT="
for /f "delims=" %%I in ('where git 2^>nul') do if not defined GIT set "GIT=%%I"
if not defined GIT for %%P in ("%ProgramFiles%\Git\cmd\git.exe" "%LOCALAPPDATA%\Programs\Git\cmd\git.exe") do if exist "%%~P" set "GIT=%%~P"
if not defined GIT for /d %%D in ("%LOCALAPPDATA%\hermes\tools\git-*") do if exist "%%~D\cmd\git.exe" set "GIT=%%~D\cmd\git.exe"
if not defined GIT (
    echo [ОШИБКА] Git не найден. Установите Git for Windows.
    pause
    exit /b 1
)

set "DOCKER="
for /f "delims=" %%I in ('where docker 2^>nul') do if not defined DOCKER set "DOCKER=%%I"
if not defined DOCKER if exist "%ProgramFiles%\Docker\Docker\resources\bin\docker.exe" set "DOCKER=%ProgramFiles%\Docker\Docker\resources\bin\docker.exe"
if not defined DOCKER (
    echo [ОШИБКА] Docker не найден. Установите Docker Desktop.
    pause
    exit /b 1
)

"%DOCKER%" info >nul 2>&1
if errorlevel 1 (
    if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" (
        echo Docker не запущен. Запускаю Docker Desktop...
        start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
        for /l %%I in (1,1,90) do (
            timeout /t 2 /nobreak >nul
            "%DOCKER%" info >nul 2>&1 && goto :docker_ready
        )
    )
    echo [ОШИБКА] Docker не запущен. Запустите Docker Desktop и повторите.
    pause
    exit /b 1
)

:docker_ready
"%DOCKER%" compose version >nul 2>&1
if errorlevel 1 (
    echo [ОШИБКА] docker compose не найден. Нужен Docker Desktop с Compose v2.
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [ВНИМАНИЕ] Создан .env из .env.example.
        echo Заполните BOT_TOKEN, CHAT_ID, CHANNEL_ID и запустите снова.
    ) else (
        echo [ОШИБКА] Файл .env не найден.
    )
    pause
    exit /b 1
)

echo [1/4] Обновляю код...
"%GIT%" pull --ff-only
if errorlevel 1 (
    echo [ОШИБКА] git pull не выполнен. Проверьте ветку и локальные изменения.
    pause
    exit /b 1
)

echo [2/4] Собираю образ...
"%DOCKER%" compose build
if errorlevel 1 (
    echo [ОШИБКА] Не удалось собрать образ.
    pause
    exit /b 1
)

echo [3/4] Запускаю контейнер...
"%DOCKER%" compose up -d
if errorlevel 1 (
    echo [ОШИБКА] Не удалось запустить контейнер.
    pause
    exit /b 1
)

echo [4/4] Статус и последние логи:
timeout /t 6 /nobreak >nul
"%DOCKER%" compose ps
"%DOCKER%" compose logs --tail=40

echo.
echo Готово. Бот обновлён и запущен.
echo Остановить: docker compose down
pause
exit /b 0
