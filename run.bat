@echo off
rem 갤러리 정리 실행 스크립트 (Windows)
rem   run.bat                  화면 열기
rem   run.bat --folder 경로     폴더를 바로 열기
rem   run.bat doctor           환경 점검
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto check_python
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto check_python
goto no_python

:check_python
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto no_python

if exist ".venv\Scripts\python.exe" goto check_requirements
echo 처음 실행: 전용 환경(.venv)을 만드는 중입니다...
%PY% -m venv .venv
if errorlevel 1 goto failed

:check_requirements
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if not errorlevel 1 goto start
echo 필요한 구성 요소를 설치하는 중입니다... 처음 한 번, 몇 분 걸립니다.
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt ".venv\requirements.installed" >nul

:start
".venv\Scripts\python.exe" -m gallery_cleaner %*
if errorlevel 1 pause
exit /b 0

:no_python
echo 파이썬 3.10 이상이 필요합니다.
echo https://www.python.org/downloads/ 에서 설치한 뒤 이 파일을 다시 실행해 주세요.
echo 설치할 때 첫 화면의 Add python.exe to PATH 를 체크하세요.
pause
exit /b 1

:failed
echo 설치에 실패했습니다. 위의 오류 메시지를 확인해 주세요.
pause
exit /b 1
