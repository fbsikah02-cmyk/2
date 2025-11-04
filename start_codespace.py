#!/usr/bin/env python3
"""
سكريبت خاص لتشغيل النظام على GitHub Codespaces
"""

import os
import sys
import subprocess
import time

def setup_display():
    """إعداد شاشة افتراضية للمتصفحات"""
    try:
        # تثبيت xvfb إذا لم يكن موجود
        subprocess.run(['sudo', 'apt-get', 'update'], check=False)
        subprocess.run(['sudo', 'apt-get', 'install', '-y', 'xvfb'], check=False)
        
        # تشغيل شاشة افتراضية
        subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1024x768x24'], 
                        stdout=subprocess.DEVNULL, 
                        stderr=subprocess.DEVNULL)
        
        # تعيين متغير البيئة
        os.environ['DISPLAY'] = ':99'
        print("✅ تم إعداد الشاشة الافتراضية")
        
    except Exception as e:
        print(f"⚠️ تحذير: لم يتم إعداد الشاشة الافتراضية: {e}")

def install_dependencies():
    """تثبيت المتطلبات"""
    try:
        print("📦 تثبيت المتطلبات...")
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', 'requirements.txt'], check=True)
        
        print("🎭 تثبيت Playwright...")
        subprocess.run([sys.executable, '-m', 'playwright', 'install', 'chromium', '--with-deps'], check=True)
        
        print("✅ تم تثبيت جميع المتطلبات")
        
    except subprocess.CalledProcessError as e:
        print(f"❌ خطأ في تثبيت المتطلبات: {e}")
        sys.exit(1)

def main():
    print("🚀 بدء تشغيل النظام على GitHub Codespaces")
    print("=" * 50)
    
    # إعداد الشاشة الافتراضية
    setup_display()
    
    # تثبيت المتطلبات
    install_dependencies()
    
    # تعيين متغيرات البيئة - 30 متصفح متوازي كل 0.5 ثانية
    os.environ['VISIT_INTERVAL'] = '3.0'  # كل 3 ثواني: متصفح جديد
    os.environ['MAX_CONCURRENT_VISITS'] = '1'  # 20 متصفحات متوازية
    os.environ['MIN_STAY_SECONDS'] = '2.0'  # 2 ثواني بعد التحميل الكامل
    os.environ['MAX_STAY_SECONDS'] = '4.0'  # 4 ثواني بعد التحميل الكامل
    
    print("🌍 إعدادات النظام:")
    print(f"   - كل {os.environ['VISIT_INTERVAL']} ثانية: متصفح جديد")
    print(f"   - حد أقصى: {os.environ['MAX_CONCURRENT_VISITS']} متصفح متوازي")
    print(f"   - مدة البقاء: {os.environ['MIN_STAY_SECONDS']}-{os.environ['MAX_STAY_SECONDS']} ثانية بعد التحميل الكامل")
    print("=" * 50)
    
    # تشغيل النظام
    try:
        print("🎯 بدء تشغيل النظام...")
        subprocess.run([sys.executable, 'auto_restart_parallel.py'])
        
    except KeyboardInterrupt:
        print("\n🛑 تم إيقاف النظام بواسطة المستخدم")
        
    except Exception as e:
        print(f"❌ خطأ في تشغيل النظام: {e}")

if __name__ == "__main__":
    main()
