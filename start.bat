@echo off
rem Starts the backend and frontend in their own windows, then opens the app.
setlocal
cd /d "%~dp0"

if not exist backend\.env (
  copy backend\.env.example backend\.env >nul
  echo Created backend\.env. Add your GROQ_API_KEY to it, then run start.bat again.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || goto :failed
  .venv\Scripts\python -m pip install -r backend\requirements-dev.txt || goto :failed
)
if not exist frontend\node_modules (
  pushd frontend
  call npm ci || goto :failed
  popd
)

start "ContractIQ backend" /d "%~dp0backend" cmd /k ..\.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000
start "ContractIQ frontend" /d "%~dp0frontend" cmd /k npm run dev
%SystemRoot%\System32\timeout.exe /t 6 /nobreak >nul
start "" http://localhost:5173
exit /b 0

:failed
echo Setup failed. See the message above.
pause
exit /b 1
