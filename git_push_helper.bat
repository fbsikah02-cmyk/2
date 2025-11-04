@echo off
echo ========================================
echo       GitHub Push Helper v2.0
echo ========================================
echo.

REM Add all changes
git add .

REM Create commit with custom or auto message
set /p message="Enter commit message (or press Enter for auto message): "
if "%message%"=="" set message=Auto update from local system

git commit -m "%message%"

REM Push updates to GitHub
echo.
echo Pushing updates to GitHub...
git push origin main

if %errorlevel% equ 0 (
    echo.
    echo SUCCESS: Updates pushed to GitHub!
    echo SUCCESS: Changes are now available in GitHub Codespaces
    echo.
    echo Ready to run in Codespaces:
    echo python start_codespace.py
) else (
    echo.
    echo ERROR: Push failed - try manual push
)

echo.
pause
