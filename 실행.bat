@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
call :smartscreen

for %%P in (python python3) do (
    where %%P >nul 2>nul
    if not errorlevel 1 (
        call %%P -c "import sys,pypdf; assert sys.version_info.major==3 and sys.version_info.minor in {9,10,11,12,13,14}" >nul 2>nul
        if not errorlevel 1 (
            call %%P -m media_review.app %*
            goto :finish
        )
    )
)

where py >nul 2>nul
if not errorlevel 1 (
    for %%V in (3.14 3.13 3.12 3.11 3.10 3.9) do (
        call py -%%V -c "import sys,pypdf; assert sys.version_info.major==3 and sys.version_info.minor in {9,10,11,12,13,14}" >nul 2>nul
        if not errorlevel 1 (
            call py -%%V -m media_review.app %*
            goto :finish
        )
    )
)

if exist "%~dp0runtime\python.exe" (
    call "%~dp0runtime\python.exe" -c "import sys,pypdf; assert sys.version_info.major==3 and sys.version_info.minor in {9,10,11,12,13,14}" >nul 2>nul
    if not errorlevel 1 (
        call "%~dp0runtime\python.exe" -m media_review.app %*
        goto :finish
    )
)

call :nopython
pause
exit /b 1

:finish
if errorlevel 1 pause
exit /b 0

rem Korean text lives below the logic: cmd mis-parses multibyte lines before it.
:smartscreen
echo SmartScreen이 표시되면 '추가 정보'를 누른 뒤 '실행'을 선택하세요.
exit /b 0

:nopython
echo 지원되는 Python 3.9~3.14와 pypdf를 찾지 못했습니다.
echo 배포 패키지에 runtime 폴더가 있는지 확인하거나 문제 해결 안내를 확인하세요.
exit /b 0
