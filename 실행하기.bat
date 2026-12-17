@echo off
chcp 65001 > nul
rem 더블클릭으로 프로그램을 실행합니다. 처음 한 번만 필요한 부품을 설치합니다.
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" goto run

echo 처음 실행이라 필요한 부품을 설치합니다. 몇 분 걸릴 수 있어요...
where py > nul 2>&1
if %errorlevel%==0 (
    py -3 -m venv .venv
) else (
    python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [오류] Python을 찾지 못했습니다.
    echo https://www.python.org/downloads/ 에서 Python을 설치하고,
    echo 설치 첫 화면에서 "Add python.exe to PATH"에 체크한 뒤 다시 실행하세요.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [오류] 부품 설치에 실패했습니다. 인터넷 연결을 확인한 뒤 다시 실행하세요.
    echo 다시 실행해도 안 되면 .venv 폴더를 지우고 실행해 보세요.
    pause
    exit /b 1
)

:run
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0
