@echo off
chcp 65001 > nul
rem 더블클릭으로 프로그램을 실행합니다. 필요한 부품이 다 설치되지 않았으면 먼저 설치합니다.
cd /d "%~dp0"

rem 설치가 끝까지 성공했을 때만 이 표시 파일을 만듭니다. 중간에 실패했으면 다음 실행 때 다시 설치합니다.
if exist ".venv\install_ok.txt" goto run

if not exist ".venv\Scripts\python.exe" (
    echo 필요한 부품을 설치할 준비를 합니다...
    where py > nul 2>&1
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [오류] Python을 찾지 못했습니다.
    echo https://www.python.org/downloads/ 에서 Python을 설치하고,
    echo 설치 첫 화면에서 "Add python.exe to PATH"에 체크한 뒤 다시 실행하세요.
    pause
    exit /b 1
)

echo 필요한 부품을 설치합니다. 몇 분 걸릴 수 있어요. 창을 닫지 마세요...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [오류] 부품 설치에 실패했습니다. 위의 빨간 글씨를 캡처해 두세요.
    echo 인터넷 연결을 확인한 뒤 다시 실행하세요. 계속 안 되면 .venv 폴더를 지우고 다시 실행해 보세요.
    pause
    exit /b 1
)
echo ok> ".venv\install_ok.txt"

:run
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0
