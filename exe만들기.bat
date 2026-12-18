@echo off
chcp 65001 > nul
rem 더블클릭하면 이 폴더의 코드로 exe를 만들어 바탕화면에 놓습니다.
cd /d "%~dp0"

if not exist ".venv\install_ok.txt" (
    echo [안내] 먼저 "실행하기.bat"을 더블클릭해서 부품 설치를 끝낸 뒤 다시 실행하세요.
    pause
    exit /b 1
)

echo exe를 만드는 중입니다. 3~10분 걸릴 수 있어요. 창을 닫지 마세요...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm NeisAutoInputV4.spec
if errorlevel 1 (
    echo.
    echo [오류] exe를 만들지 못했습니다. 위의 오류 글씨를 캡처해 두세요.
    pause
    exit /b 1
)
if not exist "dist\NEISAutoInput.exe" (
    echo.
    echo [오류] dist 폴더에 NEISAutoInput.exe가 없습니다. 백신 프로그램이 지웠는지 확인하세요.
    pause
    exit /b 1
)

rem 바탕화면 위치는 OneDrive를 쓰면 달라져서 Windows에 물어봅니다.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d = [Environment]::GetFolderPath('Desktop'); Copy-Item -LiteralPath 'dist\NEISAutoInput.exe' -Destination (Join-Path $d 'NEISAutoInput_custom.exe') -Force"
if errorlevel 1 (
    echo.
    echo [안내] 바탕화면에 복사하지 못했습니다. 이 폴더의 dist\NEISAutoInput.exe를 직접 복사해 쓰세요.
    pause
    exit /b 1
)
echo.
echo 완료! 바탕화면에 NEISAutoInput_custom.exe 를 만들었습니다.
pause
