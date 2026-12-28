@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist ".venv\Scripts\python.exe" (
    echo Python environment missing. Follow section 7 of README.txt to install dependencies.
    pause
    exit /b 1
)
for %%P in (ffmpeg.exe ffprobe.exe) do (
    where.exe %%P >nul 2>&1
    if errorlevel 1 (
        echo Cannot find %%P. Install FFmpeg and add its bin directory to PATH.
        pause
        exit /b 1
    )
)
if not defined VIDEO_AGENT_PORT set "VIDEO_AGENT_PORT=8561"
".venv\Scripts\python.exe" -m streamlit run studio.py --server.address=127.0.0.1 --server.port=%VIDEO_AGENT_PORT% --browser.serverAddress=127.0.0.1 --browser.gatherUsageStats=false --client.toolbarMode=minimal --server.showEmailPrompt=false
if errorlevel 1 pause
