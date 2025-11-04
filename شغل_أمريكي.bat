@echo off
echo ========================================
echo   متصفحات Chrome حقيقية - أمريكية
echo ========================================
echo.
echo ستظهر نوافذ Chrome حقيقية على الشاشة!
echo كل 5 ثوانٍ نافذة متصفح جديدة
echo حد أقصى 3 نوافذ مفتوحة
echo.
echo الإعدادات:
echo - الموقع: نيويورك، أمريكا
echo - اللغة: الإنجليزية الأمريكية
echo - المنطقة الزمنية: America/New_York
echo.
set MAX_CONCURRENT_VISITS=3
set MIN_STAY_SECONDS=8.0
set MAX_STAY_SECONDS=15.0
echo.
python auto_restart_parallel.py
pause
