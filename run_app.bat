@echo off
cd /d "%~dp0"
title PsuTelemetryApp - Inicio

:menu
cls
echo ==================================================
echo            PSU TELEMETRY APP - OPCIONES
echo ==================================================
echo [1] Ejecutar aplicacion directamente (sin consola)
echo [2] Compilar ejecutable (.exe) con PyInstaller
echo [3] Salir
echo.
set /p opcion="Elegi una opcion (1, 2 o 3): "

if "%opcion%"=="1" goto ejecutar
if "%opcion%"=="2" goto compilar
if "%opcion%"=="3" exit

echo Opcion no valida.
timeout /t 1 >nul
goto menu

:ejecutar
start "" pythonw "PsuTelemetryApp-beta 1.0.py"
exit

:compilar
echo.
echo Verificando PyInstaller...
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo Instalando PyInstaller...
    python -m pip install --upgrade pip
    python -m pip install pyinstaller
)

echo Compilando PsuTelemetryApp.exe...
python -m PyInstaller --noconfirm --onefile --windowed --name "PsuTelemetryApp" "PsuTelemetryApp-beta 1.0.py"

if errorlevel 1 (
    echo Hubo un error durante la compilacion.
    pause
    goto menu
)

echo.
echo Listo. El ejecutable quedo en la carpeta dist\PsuTelemetryApp.exe
pause
goto menu