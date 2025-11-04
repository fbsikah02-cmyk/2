#!/usr/bin/env python3
"""
نظام زيارات ذكي مع نقرات تلقائية - متصفح جديد كل ثانية! 🚀🎯
- كل متصفح = رابط واحد عشوائي
- 10 متصفحات متوازية = 10 زيارات نشطة  
- نقرات ذكية على الإعلانات (20% احتمال)
- 3600 زيارة/ساعة + نقرات = أرباح مضاعفة! 💰
"""

import asyncio
import json
import logging
import os
import random
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from collections import deque
import re # <-- إضافة مكتبة Regex
import gc # <-- إضافة جامع القمامة
import psutil # <-- إضافة مكتبة فحص العمليات

from playwright.async_api import async_playwright, Browser, BrowserContext, Page, TimeoutError as PlaywrightTimeoutError
from browser_runner import JsonFileLoader, normalize_targets, _env_float, _env_int, _env_bool, Proxy
from tenacity import retry, stop_after_attempt, wait_exponential
from urllib.parse import urlparse
import traceback

# --- הפחתת רעש ---
# התעלמות מהודעות DEBUG מ-playwright ו-websockets
logging.getLogger("playwright").setLevel(logging.WARNING)
logging.getLogger("websockets").setLevel(logging.WARNING)

# --- Loader classes ---
class TextFileLoader:
    """تحميل البيانات من ملف نصي، سطر بسطر."""
    def __init__(self, file_path: Union[str, Path]):
        self.file_path = Path(file_path)

    def load(self) -> List[str]:
        if not self.file_path.is_file():
            logging.warning("File not found: %s", self.file_path)
            return []
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                # تجاهل الأسطر الفارغة والتعليقات (تبدأ بـ # أو ---)
                lines = [
                    line.strip() 
                    for line in f 
                    if line.strip() and not line.strip().startswith('#') and not line.strip().startswith('---')
                ]
                return lines
        except Exception as e:
            logging.error("Error reading file %s: %s", self.file_path, e)
            return []

# قائمة بصمات متصفح متنوعة وحديثة وموسعة مع تحديد المنصة
USER_AGENTS = [
    # Windows (Chrome)
    {"platform": "windows", "agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"},
    {"platform": "windows", "agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"},
    {"platform": "windows", "agent": "Mozilla/5.0 (Windows NT 11.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"},

    # macOS (Chrome)
    {"platform": "mac", "agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"},
    {"platform": "mac", "agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"},

    # Android (Chrome Mobile)
    {"platform": "android", "agent": "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Mobile Safari/537.36"},
    {"platform": "android", "agent": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Mobile Safari/537.36"},

    # iOS (Safari & Chrome)
    {"platform": "ios", "agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/124.0.6367.88 Mobile/15E148 Safari/604.1"},
    {"platform": "ios", "agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1"},
]

# --- قائمة أحجام الشاشات حسب نوع الجهاز ---
VIEWPORT_SIZES = {
    "windows": [
        {"width": 1920, "height": 1080},
        {"width": 1536, "height": 864},
        {"width": 1366, "height": 768},
    ],
    "mac": [
        {"width": 1512, "height": 982},
        {"width": 1440, "height": 900},
        {"width": 1280, "height": 800},
    ],
    "android": [
        {"width": 412, "height": 915}, # Samsung Galaxy S20 Ultra
        {"width": 393, "height": 851}, # Google Pixel 5
        {"width": 360, "height": 740}, # Samsung Galaxy S8+
    ],
    "ios": [
        {"width": 390, "height": 844}, # iPhone 12 Pro
        {"width": 414, "height": 896}, # iPhone 11 Pro Max
        {"width": 375, "height": 667}, # iPhone 8
    ]
}

# --- الخريطة الاستراتيجية ---
# تربط كل دولة بأنواع الأجهزة المسموح بها
GEO_STRATEGY = {
    # Adult
    'FR': ['android', 'ios', 'windows'],
    'MZ': ['android'],
    'NL': ['android'], # Netherlands
    'DE': ['ios', 'mac', 'windows'],
    'US': ['mac', 'windows', 'android', 'ios', 'chrome'], # USA covers all
    # Mainstream
    'CZ': ['android'], # Czech Republic
    'MY': ['android', 'ios'], # Malaysia
    'EE': ['android'], # Estonia
    'AU': ['android', 'ios', 'windows'],
    'TH': ['android'], # Thailand
    'PH': ['android'], # Philippines
    'CH': ['android', 'ios'], # Switzerland
    'BG': ['android'], # Bulgaria
    'SK': ['android'], # Slovakia
    'NZ': ['ios'], # New Zealand
}


class ParallelRunner:
    def __init__(self):
        # --- الإعدادات الرئيسية ---
        self.proxies_loader = TextFileLoader(Path("proxies.txt"))
        self.targets_loader = JsonFileLoader(Path("targets.json"), "targets")
        self.max_concurrent = _env_int("MAX_CONCURRENT_VISITS", 15) # القيمة الافتراضية الآن 15
        self.visit_max_lifetime = _env_float("VISIT_MAX_LIFETIME", 25.0) # تم زيادة المدة لإتاحة وقت كافٍ للتفاعل مع الإعلان
        self.min_stay_seconds = _env_float("MIN_STAY_SECONDS", 2.0)
        self.max_stay_seconds = _env_float("MAX_STAY_SECONDS", 4.0)
        
        # --- متغيرات الحالة الداخلية ---
        self.proxies_list = []
        self.targets_list = []
        self.target_proxy_map = {}
        self._shutdown = False
        self.active_visits = set()
        self.browser_status = {}  # لتتبع حالة كل متصفح: {browser_id: {tabs_count, status, country, start_time}}
        self.browser_instances = {}  # لتتبع مثيلات المتصفحات النشطة: {browser_id: {browser, context, pages}}
        self.expected_tabs_per_browser = _env_int("EXPECTED_TABS_PER_BROWSER", 1)  # 1 تب لكل متصفح
        self.success_times = deque(maxlen=100)  # Track last 100 success times
        self.total_successes = 0  # Cumulative total of 200 OK loads
        self.crash_times = deque(maxlen=50)  # Track last 50 crash times
        self.crash_threshold = 5  # If >5 crashes in 10 min, reduce load
        self.reduced_mode = False
        self.reduced_since = 0
        self.status_interval = 120.0  # every 2 min for summary
        self.start_time = time.time()
        self.browser_counter = 0
        self.batch_start_time = 0 # Add this attribute
    
    def _get_country_from_proxy(self, proxy_url: str) -> Optional[str]:
        """
        يستخرج كود الدولة (مثل DE, US) من اسم المستخدم في رابط البروكسي.
        يفترض أن الصيغة هي: ...-zone-custom-region-XX:...
        """
        match = re.search(r'-zone-custom-region-([a-zA-Z]{2})', proxy_url)
        if match:
            return match.group(1).upper()
        return None

    def get_strategic_user_agent(self, country_code: Optional[str]) -> Dict[str, Any]:
        """
        يختار وكيل مستخدم (User-Agent) وحجم شاشة بناءً على الدولة والاستراتيجية.
        يعيد قاموساً يحتوي على الوكيل، المنصة، وحجم الشاشة.
        """
        # اختيار وكيل مستخدم افتراضي
        default_agent_obj = random.choice(USER_AGENTS)

        # إذا لم يتم تحديد الدولة، استخدم القيم الافتراضية
        if not country_code or country_code not in GEO_STRATEGY:
            platform = default_agent_obj['platform']
            viewport = random.choice(VIEWPORT_SIZES.get(platform, VIEWPORT_SIZES['windows']))
            return {"agent": default_agent_obj['agent'], "platform": platform, "viewport": viewport}

        # جلب المنصات المسموح بها
        allowed_platforms = GEO_STRATEGY[country_code]
        if 'chrome' in allowed_platforms:
            if 'windows' not in allowed_platforms: allowed_platforms.append('windows')
            if 'mac' not in allowed_platforms: allowed_platforms.append('mac')

        # فلترة وكلاء المستخدم
        eligible_agents = [ua for ua in USER_AGENTS if ua['platform'] in allowed_platforms]
        if not eligible_agents:
            eligible_agents = USER_AGENTS # Fallback

        # اختيار وكيل مستخدم ومنصة وحجم شاشة متوافق
        selected_agent_obj = random.choice(eligible_agents)
        platform = selected_agent_obj['platform']
        viewport = random.choice(VIEWPORT_SIZES.get(platform, VIEWPORT_SIZES['windows']))

        return {"agent": selected_agent_obj['agent'], "platform": platform, "viewport": viewport}

    async def run(self):
        """تشغيل النظام على شكل دفعات (batches)"""
        logging.info("🚀 Starting parallel engine in BATCH mode.")
        logging.info("A batch of %d browsers will run for a maximum of %.1f seconds.", self.max_concurrent, self.visit_max_lifetime)
        
        async with async_playwright() as playwright:
            # تحميل البيانات مرة واحدة
            proxy_urls = self.proxies_loader.load()
            self.proxies_list = [Proxy(url=url, label=url) for url in proxy_urls]
            
            self.targets_list = normalize_targets(self.targets_loader.load())

            if not self.proxies_list or not self.targets_list:
                logging.error("No proxies or targets available. Exiting.")
                return
            
            batch_number = 0
            while not self._shutdown:
                batch_number += 1
                logging.info("="*50)
                logging.info(" launching BATCH #%d ", batch_number)
                logging.info("="*50)

                active_batch_tasks = set()
                self.batch_start_time = time.time() # Set batch start time

                for i in range(self.max_concurrent):
                    if not self.proxies_list or not self.targets_list:
                        logging.warning("No more proxies or targets for this batch.")
                        break

                    target_to_use = random.choice(self.targets_list)
                    target_url = target_to_use.url

                    proxy_index = (batch_number * self.max_concurrent + i) % len(self.proxies_list)
                    proxy_to_use = self.proxies_list[proxy_index]
                    
                    country_code = self._get_country_from_proxy(proxy_to_use.url)

                    # هنا لا نستخدم wait_for، لأننا سندير المهلة بأنفسنا
                    visit_task = asyncio.create_task(
                        self._single_visit(playwright, proxy_to_use, target_url, country_code)
                    )
                    active_batch_tasks.add(visit_task)
                    logging.debug("Launched browser #%d for batch %d (Proxy: %s)", i + 1, batch_number, country_code or "Unknown")
                    
                    # --- ✅ إضافة تأخير بسيط لتقليل الضغط على الشبكة ---
                    await asyncio.sleep(random.uniform(0.1, 0.4))

                # انتظر حتى انتهاء المهلة الزمنية للدورة
                logging.info("Batch #%d is running. Waiting for %.1f seconds...", batch_number, self.visit_max_lifetime)
                try:
                    await asyncio.sleep(self.visit_max_lifetime)
                except asyncio.CancelledError:
                    logging.info("Shutdown signal received during sleep.")
                    self._shutdown = True # Ensure shutdown propagates

                logging.warning("TIME'S UP for batch #%d. Terminating all tasks...", batch_number)

                # إلغاء جميع المهام التي لا تزال قيد التشغيل في هذه الدفعة
                for task in active_batch_tasks:
                    if not task.done():
                                task.cancel()
                
                # انتظر حتى يتم الإلغاء بشكل كامل
                results = await asyncio.gather(*active_batch_tasks, return_exceptions=True)
                
                # تسجيل أي أخطاء تم جمعها للتأكد من "الاعتراف" بها ومنع خطأ "Future exception"
                for result in results:
                    if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                        logging.debug("Gathered exception from a finished task: %s", result)
                
                logging.info("Batch #%d finished. All browsers terminated.", batch_number)
                
                if self._shutdown:
                    break

                # --- ✅ إضافة استراحة وتنظيف للذاكرة بين الدفعات ---
                logging.info("--- Batch cooldown. Starting system cleanup... ---")
                await self._force_cleanup_chrome_processes()
                gc.collect()  # Explicitly run garbage collection
                await asyncio.sleep(3) # Pause to let OS reclaim resources

    async def _force_cleanup_chrome_processes(self):
        """Forcefully terminates any lingering Chrome/Chromium processes using psutil."""
        logging.debug("Performing aggressive cleanup of browser processes...")
        killed_count = 0
        process_names_to_kill = ["chrome", "msedge"] # Add other browser names if needed

        for proc in psutil.process_iter(['pid', 'name']):
            try:
                proc_name = proc.info['name'].lower()
                # Check if any of the target process names are in the current process name
                if any(target_name in proc_name for target_name in process_names_to_kill):
                    p = psutil.Process(proc.info['pid'])
                    p.kill()
                    killed_count += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                # Ignore processes that are already gone or we can't access
                pass
        
        if killed_count > 0:
            logging.info("🧹 Aggressive cleanup terminated %d lingering browser processes.", killed_count)


    async def update_status(self):
        # تعطيل هذه الدالة في وضع الدفعات لأنها لم تعد منطقية
        pass

    def _cleanup_finished_visits(self):
        """إزالة الزيارات المنتهية من القائمة النشطة"""
        before = len(self.active_visits)
        finished = {task for task in self.active_visits if task.done()}
        self.active_visits -= finished
        after = len(self.active_visits)
        if before != after:
            logging.debug("Cleaned up %d finished visits, active now: %d", before - after, after)
            
            # تنظيف المتصفحات المنتهية من browser_status
            for task in finished:
                try:
                    if task.exception():
                        logging.debug("Task finished with exception: %s", task.exception())
                    # Try to get browser_id from task if possible, but skip for now
                except Exception as e:
                    logging.debug("Error checking finished task: %s", e)
                pass
    
    def _update_browser_status(self, browser_id, tabs_count=None, status=None, country=None, expected_tabs=None, close_time=None):
        """تحديث حالة متصفح معين"""
        if browser_id not in self.browser_status:
            self.browser_status[browser_id] = {
                'tabs_count': 0,
                'expected_tabs': expected_tabs or self.expected_tabs_per_browser,  # افتراضي
                'status': 'starting',
                'country': country or 'unknown',
                'start_time': time.time()
            }
        
        if tabs_count is not None:
            self.browser_status[browser_id]['tabs_count'] = tabs_count
        if expected_tabs is not None:
            self.browser_status[browser_id]['expected_tabs'] = expected_tabs
        if status is not None:
            self.browser_status[browser_id]['status'] = status
        if country is not None:
            self.browser_status[browser_id]['country'] = country
        if close_time is not None:
            self.browser_status[browser_id]['close_time'] = close_time
    
    def _remove_browser_status(self, browser_id):
        """إزالة متصفح من قائمة المراقبة"""
        if browser_id in self.browser_status:
            del self.browser_status[browser_id]
    
    async def _monitor_all_browsers(self):
        """مراقبة نشطة لجميع المتصفحات النشطة"""
        if not self.browser_status:
            return
        
        for browser_id, status_info in list(self.browser_status.items()):
            try:
                # إذا كان المتصفح في مرحلة فتح التابات أو مراقبة، نتحقق من حالته
                if status_info['status'] in ['opening_tabs', 'tabs_opened', 'monitoring']:
                    # التحقق من أن المتصفح لا يزال نشطاً
                    if browser_id in self.browser_instances:
                        browser_data = self.browser_instances[browser_id]
                        
                        # التحقق من عدد التابات الفعلي
                        if 'pages' in browser_data and browser_data['pages']:
                            actual_tabs = len([p for p in browser_data['pages'] if not p.is_closed()])
                            expected_tabs = status_info.get('expected_tabs', self.expected_tabs_per_browser)
                            
                            if actual_tabs != status_info['tabs_count']:
                                logging.debug("[Browser #%s] 🔄 Tab count updated: %d -> %d (expected: %d)", 
                                           browser_id, status_info['tabs_count'], actual_tabs, expected_tabs)
                                self._update_browser_status(browser_id, tabs_count=actual_tabs)
                            
                            # إذا كان المتصفح في مرحلة فتح التابات، نتحقق من حالة كل تاب
                            if status_info['status'] == 'opening_tabs':
                                loading_tabs = []
                                loaded_tabs = []
                                
                                for idx, page in enumerate(browser_data['pages'], 1):
                                    try:
                                        if page.is_closed():
                                            continue
                                        
                                        ready_state = await page.evaluate("document.readyState")
                                        
                                        is_loading = await page.evaluate("""
                                            () => {
                                                const hasLoading = document.querySelector('[class*="loading"], [id*="loading"], [class*="spinner"], [class*="loader"]');
                                                return hasLoading !== null;
                                            }
                                        """)
                                        
                                        if ready_state == "complete" and not is_loading:
                                            loaded_tabs.append(idx)
                                        else:
                                            loading_tabs.append(idx)
                                            
                                    except Exception as e:
                                        logging.debug("[Browser #%s] Error checking tab %d: %s", browser_id, idx, e)
                                
                                if loaded_tabs:
                                    logging.debug("[Browser #%s] 📊 Tabs status: %d loaded (tabs: %s), %d loading (tabs: %s)", 
                                               browser_id, len(loaded_tabs), loaded_tabs, len(loading_tabs), loading_tabs)
                                
            except Exception as e:
                logging.debug("[Browser #%s] Error monitoring browser: %s", browser_id, e)
                pass
    
    def _register_browser_instance(self, browser_id, browser, context, pages=None):
        """تسجيل مثيل المتصفح للمراقبة"""
        self.browser_instances[browser_id] = {
            'browser': browser,
            'context': context,
            'pages': pages or []
        }
    
    def _update_browser_pages(self, browser_id, pages):
        """تحديث قائمة صفحات المتصفح"""
        if browser_id in self.browser_instances:
            self.browser_instances[browser_id]['pages'] = pages
    
    def _unregister_browser_instance(self, browser_id):
        """إلغاء تسجيل مثيل المتصفح"""
        if browser_id in self.browser_instances:
            del self.browser_instances[browser_id]
    
    def _print_browser_status(self):
        # تعطيل هذه الدالة في وضع الدفعات
        pass

    async def _run_visit_with_timeout(self, playwright, proxy, target_url, country_code):
        # لم نعد نستخدم هذه الدالة، المنطق الآن في `run`
        try:
            await self._single_visit(playwright, proxy, target_url, country_code)
        except asyncio.CancelledError:
            logging.debug("Visit task for %s was cancelled as part of batch termination.", target_url)
        except Exception as e:
            logging.error("Unhandled exception in _run_visit_with_timeout: %s", e, exc_info=True)


    async def _single_visit(self, playwright, proxy, target_url: str, country_code: Optional[str]):
        """زيارة واحدة - تفتح 1 رابط، وتغلق."""
        browser = None
        context = None
        browser_id = "unknown"
        
        try:
            logging.debug("🚀 Starting _single_visit...")
            
            # طباعة معلومات البروكسي وتحديد البلد
            proxy_info = proxy.to_playwright()
            
            # تحديد البلد من البروكسي
            country = country_code or "US" # قيمة افتراضية في حالة عدم التمكن من التحديد
            
            # قاموس إعدادات المناطق حسب الدولة مع مواقع جغرافية متعددة
            LOCALE_SETTINGS = {
                "US": {
                    "locale": "en-US", "timezone": "America/New_York", "name": "United States 🇺🇸",
                    "geolocations": [
                        {'latitude': 40.7128, 'longitude': -74.0060},  # New York
                        {'latitude': 34.0522, 'longitude': -118.2437}, # Los Angeles
                        {'latitude': 41.8781, 'longitude': -87.6298},  # Chicago
                        {'latitude': 29.7604, 'longitude': -95.3698},  # Houston
                    ]
                },
                "JP": {
                    "locale": "ja-JP", "timezone": "Asia/Tokyo", "name": "Japan 🇯🇵",
                    "geolocations": [
                        {'latitude': 35.6762, 'longitude': 139.6503}, # Tokyo
                        {'latitude': 34.6937, 'longitude': 135.5023}, # Osaka
                        {'latitude': 43.0618, 'longitude': 141.3545}, # Sapporo
                    ]
                },
                "AU": {
                    "locale": "en-AU", "timezone": "Australia/Sydney", "name": "Australia 🇦🇺",
                    "geolocations": [
                        {'latitude': -33.8688, 'longitude': 151.2093}, # Sydney
                        {'latitude': -37.8136, 'longitude': 144.9631}, # Melbourne
                        {'latitude': -27.4698, 'longitude': 153.0251}, # Brisbane
                    ]
                },
                "CA": {
                    "locale": "en-CA", "timezone": "America/Toronto", "name": "Canada 🇨🇦",
                    "geolocations": [
                        {'latitude': 43.6532, 'longitude': -79.3832}, # Toronto
                        {'latitude': 45.5017, 'longitude': -73.5673}, # Montreal
                        {'latitude': 49.2827, 'longitude': -123.1207},# Vancouver
                    ]
                },
                "NO": {
                    "locale": "nb-NO", "timezone": "Europe/Oslo", "name": "Norway 🇳🇴",
                    "geolocations": [
                        {'latitude': 59.9139, 'longitude': 10.7522},  # Oslo
                        {'latitude': 60.3913, 'longitude': 5.3221},   # Bergen
                        {'latitude': 63.4305, 'longitude': 10.3951},  # Trondheim
                    ]
                },
                "CH": {
                    "locale": "de-CH", "timezone": "Europe/Zurich", "name": "Switzerland 🇨🇭",
                    "geolocations": [
                        {'latitude': 47.3769, 'longitude': 8.5417},   # Zurich
                        {'latitude': 46.2044, 'longitude': 6.1432},   # Geneva
                        {'latitude': 46.9480, 'longitude': 7.4474},   # Bern
                    ]
                },
                "DK": {
                    "locale": "da-DK", "timezone": "Europe/Copenhagen", "name": "Denmark 🇩🇰",
                    "geolocations": [
                        {'latitude': 55.6761, 'longitude': 12.5683}, # Copenhagen
                        {'latitude': 56.1629, 'longitude': 10.2039}, # Aarhus
                    ]
                },
            }
            
            # اختيار الإعدادات بناءً على الدولة، مع العودة إلى US كخيار افتراضي
            settings = LOCALE_SETTINGS.get(country, LOCALE_SETTINGS["US"])
            locale = settings["locale"]
            timezone = settings["timezone"]
            geolocation = random.choice(settings["geolocations"])  # اختيار مدينة عشوائية
            country_name = settings["name"]
            
            logging.debug("Using proxy from %s, emulating location: %s", country_name, geolocation)
            
            # --- اختيار بصمة متصفح وحجم شاشة استراتيجي ---
            strategic_choice = self.get_strategic_user_agent(country)
            user_agent = strategic_choice['agent']
            platform = strategic_choice['platform']
            viewport = strategic_choice['viewport']
            
            logging.debug("[Browser #%s] 💡 Strategic Choice for %s: Platform=%s, Viewport=%sx%s", 
                         "new", country, platform.upper(), viewport['width'], viewport['height'])

            # إطلاق متصفح حقيقي (Chrome/Chromium)
            browser = await playwright.chromium.launch(
                headless=_env_bool("PLAYWRIGHT_HEADLESS", True),  # Default: headless for Codespaces
                proxy=proxy_info,
                timeout=5000, # <-- إضافة مهلة 5 ثوانٍ للاتصال بالبروكسي
                args=[
                    '--no-sandbox',
                    '--disable-blink-features=AutomationControlled',
                    '--exclude-switches=enable-automation',
                    '--disable-extensions-except',
                    '--disable-plugins-discovery',
                    '--no-first-run',
                    '--no-default-browser-check',
                    '--disable-default-apps',
                    '--disable-popup-blocking',
                    '--disable-translate',
                    '--disable-background-timer-throttling',
                    '--disable-renderer-backgrounding',
                    '--disable-backgrounding-occluded-windows',
                    '--disable-ipc-flooding-protection',
                    '--disable-dev-shm-usage',
                    '--disable-gpu-sandbox',
                    '--disable-software-rasterizer',
                    '--disable-background-networking',
                    '--disable-default-apps',
                    '--disable-sync',
                    '--no-pings',
                    '--window-size=1366,768',
                    f'--window-position={random.randint(0, 100)},{random.randint(0, 50)}',
                    f'--user-agent={user_agent}'
                ]
            )
            
            context = await browser.new_context(
                user_agent=user_agent,
                viewport=viewport, # <-- تطبيق حجم الشاشة الديناميكي
                locale=locale,  # اللغة حسب البلد
                timezone_id=timezone,  # المنطقة الزمنية حسب البلد
                geolocation=geolocation,  # الموقع الجغرافي حسب البلد
                permissions=['geolocation'],
                ignore_https_errors=True,  # تجاهل أخطاء SSL للبروكسي
                extra_http_headers={
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
                    'Accept-Language': f'{locale.replace("-", "-").lower()},{locale.split("-")[0]};q=0.9' if country != "JP" else 'ja,en;q=0.9',
                    'Accept-Encoding': 'gzip, deflate, br',
                    'DNT': '1',
                    'Connection': 'keep-alive',
                    'Upgrade-Insecure-Requests': '1',
                    'Sec-Fetch-Dest': 'document',
                    'Sec-Fetch-Mode': 'navigate',
                    'Sec-Fetch-Site': 'none',
                    'Sec-Fetch-User': '?1',
                    'Cache-Control': 'max-age=0'
                }
            )
            
            # استخراج browser_id من country
            browser_id = f"{country}_{random.randint(1000, 9999)}"
            
            # فتح تبويب واحد ومحاولة تحميله
            page = await self._open_single_tab_wait_load(context, browser_id, tab_num=1, url=target_url)
            
            if page:
                logging.info("[Browser #%s] Page loaded successfully. Starting user simulation...", browser_id)
                await self._simulate_user_behavior(page, self.visit_max_lifetime / 2) # نصف الوقت للمحاكاة
                logging.info("[Browser #%s] Simulation finished.", browser_id)
            else:
                logging.warning("[Browser #%s] Page did not load or has no meaningful content.", browser_id)

        except asyncio.CancelledError:
            logging.debug("[Browser #%s] Visit for %s was cancelled.", browser_id, target_url)
            # سيتم التنظيف في finally
        except Exception as e:
            logging.warning("[Browser #%s] Visit failed critically: %s", browser_id, str(e))
        finally:
            # --- التنظيف المركزي والآمن ---
            # هذا يضمن أن كل شيء يتم إغلاقه دائمًا، بغض النظر عن النجاح أو الفشل.
            logging.debug("[Browser #%s] Cleaning up resources...", browser_id)
            try:
                if context and not context.is_closed():
                    await context.close()
                if browser and browser.is_connected():
                    await browser.close()
                logging.info("[Browser #%s] Browser closed.", browser_id)
            except Exception as final_close_e:
                logging.debug("[Browser #%s] Error during final cleanup close: %s", browser_id, final_close_e)

    async def _open_single_tab_wait_load(self, context, browser_id, tab_num, url):
        """
        Tries to open a tab and load content.
        Returns the page object on success, or None on failure.
        Crucially, it NEVER closes the page itself.
        """
        page = None
        try:
            logging.debug("[Browser #%s] === Starting tab %d ===", browser_id, tab_num)
            
            page = await context.new_page()
            
            # إخفاء علامات الأتمتة
            await page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined,
                });
                Object.defineProperty(navigator, 'plugins', {
                    get: () => [1, 2, 3, 4, 5],
                });
                window.chrome = { runtime: {} };
            """)
            
            # إضافة referer مختلف لكل تاب
            await page.set_extra_http_headers({
                'Referer': url,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'gzip, deflate, br',
                'DNT': '1',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
                'Sec-Fetch-Dest': 'document',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Site': 'cross-site',
                'Sec-Fetch-User': '?1',
                'Cache-Control': 'max-age=0'
            })
            
            logging.debug("[Browser #%s] Opening tab %d: %s", browser_id, tab_num, url)
            
            # انتظار قصير قبل فتح الرابط
            await asyncio.sleep(random.uniform(0.1, 0.3))
            
            # محاولة واحدة فقط لتحميل الصفحة
            response = None
            try:
                # الوضع السريع: مهلة تحميل 12 ثانية
                timeout_ms = 12_000  # 12 seconds

                page_goto_kwargs = {
                    "timeout": timeout_ms,
                    "wait_until": "load",  # الانتظار للتحميل الكامل للتعامل مع إعادة التوجيه
                }
                start_time = time.time()
                response = await page.goto(url, **page_goto_kwargs)
                load_time = time.time() - start_time
            
                status = response.status if response else 0
                success = 200 <= status < 400

            except Exception as e:
                logging.warning("Visit failed for %s: %s", url, str(e))
                self.crash_times.append(time.time())
                # لا تقم بإغلاق الصفحة هنا، فقط أرجع None
                return None

            if response and response.status == 200:
                # --- فحص ذكي ومتقدم للمحتوى الفعلي ---
                try:
                    # --- حساب المهلة الآمنة والديناميكية ---
                    # هذا يضمن أن الانتظار لن يتجاوز الوقت المتبقي في الدورة
                    time_since_batch_start = time.time() - self.batch_start_time
                    remaining_time_ms = (self.visit_max_lifetime - time_since_batch_start) * 1000
                    
                    # الوضع السريع: مهلة انتظار المحتوى 8 ثوانٍ
                    # استخدم المهلة الأقصر: 8 ثوانٍ كحد أقصى، أو الوقت المتبقي ناقص هامش أمان
                    safe_timeout_ms = max(1000, min(8000, remaining_time_ms - 500))

                    logging.debug("[Browser #%s] Calculating safe timeout: %.1fs remaining in batch, using %.1fs for content check.",
                                 browser_id, remaining_time_ms / 1000, safe_timeout_ms / 1000)

                    meaningful_content_selectors = [
                        'iframe[src]',
                        'a[href]',
                        'button',
                        'h1',
                        'p'
                    ]
                    await page.locator(','.join(meaningful_content_selectors)).first.wait_for(timeout=safe_timeout_ms)
                    logging.debug("[Browser #%s] ✅ Meaningful content detected on page.", browser_id)
                except Exception as e:
                    # التعامل مع جميع الأخطاء هنا، بما في ذلك Timeout، لمنع "Future exception was never retrieved"
                    if "Timeout" in type(e).__name__:
                        # هذا هو التايم أوت المتوقع عندما لا يتم تحميل المحتوى
                        logging.warning("[Browser #%s] ⚠️ Page loaded but no meaningful content found within 7s.", browser_id)
                    else:
                        # أي خطأ آخر يحدث أثناء فحص المحتوى
                        logging.warning("[Browser #%s] ⚠️ Error while checking for content: %s.", browser_id, e)
                    return None # Always return None on failure
            
                # --- فحص المحتوى لكشف المشاكل وإغلاق المتصفح ---
                
                # 1. فحص لكلمة "Anonymous Proxy detected"
                try:
                    proxy_detected_locator = page.locator('text=/Anonymous Proxy detected/i').first
                    if await proxy_detected_locator.is_visible(timeout=1000):
                        logging.warning("[Browser #%s] 🕵️ Proxy detected by website for %s.", browser_id, url)
                        return None # معاملتها كفشل
                except Exception:
                    pass # النص غير موجود، وهذا جيد

                # 2. فحص لخطأ 403 "Access Denied"
                try:
                    # نتحقق من وجود كلا النصين في الصفحة
                    access_denied_locator = page.locator('text=/Access to.*was denied/i').first
                    error_403_locator = page.locator('text=/HTTP ERROR 403/i').first
                    
                    if await access_denied_locator.is_visible(timeout=500) and await error_403_locator.is_visible(timeout=500):
                        logging.warning("[Browser #%s] 🚫 Access Denied (403) for %s.", browser_id, url)
                        return None # معاملتها كفشل
                except Exception:
                    pass # النص غير موجود، وهذا جيد

                # --- تسجيل الرابط النهائي بعد إعادة التوجيه ---
                final_url = page.url
                logging.debug("[Browser #%s] ✅ Successfully loaded page for %s", browser_id, url)
                logging.debug("[Browser #%s] ↪️  Final URL after redirect: %s", browser_id, final_url)
                
                # --- رسالة تأكيد الزيارة الحقيقية ---
                logging.info("[Browser #%s] 🎯 زيارة حقيقية ناجحة! سيتم الآن محاكاة المستخدم.", browser_id)
                
                return page

            # إذا لم يكن الرد 200، أغلق واعتبره فشلاً
            logging.warning("[Browser #%s] Tab %d failed with status %s for %s", browser_id, tab_num, status, url)
            return None
            
        except asyncio.CancelledError:
            logging.debug("[Browser #%s] Tab %d opening was cancelled by batch timer.", browser_id, tab_num)
            raise # Propagate cancellation to be handled by _single_visit
            
        except Exception as e:
            logging.error("[Browser #%s] Critical error opening tab %d: %s", browser_id, tab_num, str(e))
            return None
    
    async def _simulate_user_behavior(self, page: Page, duration_seconds: float):
        """Simulates random user behavior on a page for a given duration."""
        end_time = time.time() + duration_seconds

        try:
            # --- خطوة "الإحماء": تفاعل أولي لتحفيز تحميل كل المحتوى (Lazy-loading) ---
            logging.info("Performing warm-up interaction to trigger lazy-loaded content...")
            # انتظر قليلاً للسماح بتشغيل السكربتات الأولية
            await page.wait_for_timeout(random.uniform(1000, 2000))
            # قم بتمرير بسيط للأسفل ثم للأعلى لتحفيز أي أحداث تحميل عند التمرير
            await page.mouse.wheel(0, random.randint(150, 300))
            await page.wait_for_timeout(random.uniform(500, 1000))
            await page.mouse.wheel(0, random.randint(-100, -50))
            # انتظر لحظة للسماح للإعلانات بالظهور
            await page.wait_for_timeout(random.uniform(1000, 1500))


            # --- الأولوية: محاولة النقر على إعلان داخل iframe ---
            ad_clicked = await self._try_click_ad_in_iframe(page)

            if ad_clicked:
                # إذا تم النقر على الإعلان، انتظر قليلاً لرؤية الصفحة الجديدة
                await page.wait_for_timeout(random.uniform(5000, 8000))
                # إنهاء المحاكاة بعد النقر الناجح على الإعلان
                return

            # --- إذا لم يتم النقر على إعلان، أكمل السلوك العادي ---
            while time.time() < end_time:
                action = random.choice(['scroll', 'move', 'wait', 'click_internal'])
                
                if action == 'scroll':
                    scroll_amount = random.randint(200, 800) * random.choice([-1, 1])
                    await page.mouse.wheel(0, scroll_amount)
                    logging.debug("Simulating scroll.")
                
                elif action == 'move':
                    x, y = random.randint(100, 800), random.randint(100, 600)
                    await page.mouse.move(x, y, steps=random.randint(5, 15))
                    logging.debug("Simulating mouse move.")

                elif action == 'click_internal':
                    # محاولة النقر على رابط داخلي (ليس إعلان)
                    await self._try_click_internal_link(page)

                elif action == 'wait':
                    logging.debug("Simulating wait.")

                await page.wait_for_timeout(random.uniform(1000, 3000))

        except Exception as e:
            logging.warning("An error occurred during user simulation: %s", e)


    async def _try_click_embedded_ad_link(self, page: Page) -> bool:
        """
        Tries to find and click an embedded ad-like link using a robust procedural method.
        This is a fallback for when no <iframe> ads are found.
        """
        logging.info("Starting targeted search for clickable ad containers based on HTML structure...")
        try:
            # --- البحث الدقيق بناءً على تحليل الكود المصدري ---
            # ابحث عن كل الروابط التي تطابق النمط الدقيق للإعلانات في الموقع
            # (رابط داخل حاوية إعلانية)
            ad_links = await page.locator('div[class*="container"] a[class*="_link"]').all()

            potential_ads = []
            for link in ad_links:
                try:
                    # تحقق من أن الرابط مرئي وقابل للنقر
                    if await link.is_visible():
                        potential_ads.append(link)
                except Exception:
                    # العنصر قد يصبح قديماً، تجاهله
                    continue
            
            if potential_ads:
                logging.info("Found %d potential ad links based on structure. Clicking one randomly...", len(potential_ads))
                ad_to_click = random.choice(potential_ads)
                
                # --- [متقدم] التعامل مع فتح الإعلان في تاب جديد ---
                context = page.context
                # استمع لحدث "فتح صفحة جديدة" واحصل على الصفحة الجديدة
                async with context.expect_page() as new_page_info:
                    # استخدم click() بقوة لضمان النقر
                    await ad_to_click.click(timeout=5000, force=True)
                
                new_page = await new_page_info.value
                logging.info("Ad opened in a new tab. Switching to interact...")
                
                # امنح الصفحة الجديدة وقتاً للتحميل
                await new_page.wait_for_load_state('domcontentloaded', timeout=10000)
                
                # قم بمحاكاة تفاعل بسيط في صفحة الإعلان
                logging.info("Simulating interaction on ad page...")
                await new_page.wait_for_timeout(random.uniform(2000, 4000))
                await new_page.mouse.wheel(0, random.randint(200, 500))
                await new_page.wait_for_timeout(random.uniform(1000, 3000))
                
                logging.info("✅ Ad interaction complete!")
                
                # أغلق صفحة الإعلان بعد الانتهاء
                await new_page.close()

                return True # تم النقر والتفاعل بنجاح
            else:
                logging.info("No visible ad links matching the specific structure were found.")
                return False

        except Exception as e:
            logging.warning("An error occurred during targeted ad search: %s", e)
            return False

    async def _try_click_ad_in_iframe(self, page: Page) -> bool:
        """Tries to find and click a link within an iframe, likely an ad."""
        logging.info("Waiting for ad iframes to load...")
        try:
            # انتظر حتى يظهر إطار iframe واحد على الأقل، أو لمدة 5 ثوانٍ
            await page.wait_for_selector('iframe', state='attached', timeout=5000)
            logging.info("Ad iframe detected. Proceeding to check for clicks.")
        except Exception:
            # هذا يعني أنه لم يتم العثور على أي iframe خلال المهلة الزمنية
            logging.info("No iframes appeared after waiting. Assuming no ads.")
            # --- إذا لم يتم العثور على iframes، ابحث عن إعلانات مدمجة ---
            logging.info("Searching for embedded ad links as a fallback...")
            return await self._try_click_embedded_ad_link(page)

        # البحث عن كل إطارات iframe في الصفحة
        iframes = page.frames[1:]  # تجاهل الإطار الرئيسي (الأول)
        if not iframes:
            # هذا التحقق احترازي، من المفترض ألا نصل إلى هنا
            logging.warning("An iframe was detected, but could not be listed. Skipping ad click.")
            return False

        logging.info("Found %d iframe(s). Checking for clickable ads...", len(iframes))
        
        # ترتيب الإطارات عشوائياً
        random.shuffle(iframes)

        for frame in iframes:
            try:
                # ابحث عن أول رابط أو زر داخل الـ iframe
                clickable_element = frame.locator('a[href], button, [onclick], input[type="button"], input[type="submit"]').first
                
                # امنحه مهلة قصيرة للظهور
                await clickable_element.wait_for(timeout=2000)

                if await clickable_element.is_visible():
                    logging.info("Found a potential ad! Attempting to click...")
                    # انقر على العنصر
                    await clickable_element.click(timeout=5000)
                    logging.info("✅ Ad clicked successfully!")
                    return True

            except Exception as e:
                # هذا متوقع إذا كان الـ iframe فارغًا أو لا يحتوي على روابط
                logging.debug("Could not click in an iframe (this is normal): %s", e)
                continue
        
        logging.info("No clickable ads found in any iframes.")
        return False

    async def _try_click_internal_link(self, page: Page):
        """Tries to click a random internal link on the main page."""
        try:
            # ابحث عن كل الروابط في الصفحة الرئيسية
            links = page.locator('a[href]').all()
            
            if links:
                random_link = random.choice(await links)
                if await random_link.is_visible():
                    logging.info("Clicking an internal link...")
                    await random_link.click(timeout=3000)
                    await page.wait_for_timeout(random.uniform(2000, 4000)) # انتظر بعد النقر
        except Exception as e:
            logging.debug("Could not click an internal link: %s", e)


    def stop(self):
        """إيقاف النظام"""
        self._shutdown = True


def configure_logging():
    logging_level = os.getenv("LOG_LEVEL", "INFO").upper()
    
    logging.basicConfig(
        level=getattr(logging, logging_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(message)s",
    )


def install_signal_handlers(runner):
    def handle_signal(signum, _frame):
        logging.info("Received signal %s, shutting down...", signum)
        runner.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, AttributeError):
            pass


async def main():
    configure_logging()
    
    runner = ParallelRunner()
    install_signal_handlers(runner)
    
    try:
        # لم نعد بحاجة لتشغيل update_status بشكل منفصل
        await runner.run()
    except KeyboardInterrupt:
        runner.stop()
    except Exception as e:
        logging.error("Fatal error in parallel runner: %s", str(e))
        runner.stop()


if __name__ == "__main__":
    asyncio.run(main())
