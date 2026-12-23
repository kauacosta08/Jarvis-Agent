@echo off
rem Inicia o Jarvis com o Python do venv (de preferencia fora do OneDrive).
rem Argumentos opcionais: --tecla | --texto | --mudo | --acordado
rem Ordem de busca do Python: variavel JARVIS_PYTHON > .venv desta pasta > %USERPROFILE%\venvs\jarvis > "python" do PATH.
cd /d "%~dp0"
set "PY=python"
if exist "%USERPROFILE%\venvs\jarvis\Scripts\python.exe" set "PY=%USERPROFILE%\venvs\jarvis\Scripts\python.exe"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if defined JARVIS_PYTHON set "PY=%JARVIS_PYTHON%"
:inicio
"%PY%" main.py %*
rem Codigo 75 = reinicio programado (libera o pequeno vazamento de VRAM do CUDA): abre de novo.
if %errorlevel%==75 goto inicio
if errorlevel 1 pause
