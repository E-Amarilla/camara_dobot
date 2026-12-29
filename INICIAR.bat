@echo off
cd /d "%~dp0"
rem Usa el entorno de Python ya instalado en proy_camara
set PY=%~dp0..\proy_camara\.venv\Scripts\python.exe
if not exist "%PY%" (echo No se encuentra %PY% & pause & exit /b 1)
start "" /min cmd /c "timeout /t 8 >nul & start http://127.0.0.1:8000/"
"%PY%" -m tools.run_server %*
pause
