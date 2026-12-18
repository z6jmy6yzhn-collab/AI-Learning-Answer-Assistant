
@echo off
setlocal
cd /d "%~dp0"

echo === AI 學習答題助手 Windows 建置 ===

if not exist "app.ico" (
    echo [錯誤] 找不到 app.ico，請確認它與 app.py 在同一層。
    exit /b 1
)

where py >nul 2>nul
if errorlevel 1 (
    echo [錯誤] 找不到 Python Launcher
    exit /b 1
)

set "ISCC_EXE="
where ISCC.exe >nul 2>nul && set "ISCC_EXE=ISCC.exe"

if not defined ISCC_EXE if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"

if not defined ISCC_EXE (
    echo [錯誤] 找不到 Inno Setup 6 編譯器
    exit /b 1
)

py -3 -m venv .venv
if errorlevel 1 goto :error

call .venv\Scripts\activate.bat

python -m pip install --upgrade pip
if errorlevel 1 goto :error

python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :error

pyinstaller --noconfirm --clean --onefile --windowed --icon=app.ico --name "AI 學習答題助手" --collect-all pynput --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 app.py
if errorlevel 1 goto :error

"%ISCC_EXE%" installer.iss
if errorlevel 1 goto :error

echo [完成] installer_output\AI 學習答題助手_1.0_Setup.exe
exit /b 0

:error
echo [錯誤] Windows 安裝檔建置失敗
exit /b 1
