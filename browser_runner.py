import asyncio
import json
import logging
import os
import random
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logging.warning("Invalid float for %s=%s; falling back to %s", name, raw, default)
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logging.warning("Invalid integer for %s=%s; falling back to %s", name, raw, default)
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if not raw:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Target:
    url: str
    name: Optional[str] = None
    expect_status: Optional[int] = None
    stay_seconds: Optional[float] = None
    wait_until: Optional[str] = None
    timeout: Optional[float] = None
    headers: Optional[Dict[str, str]] = None
    referer: Optional[str] = None
    user_agent: Optional[str] = None
    screenshot_path: Optional[str] = None


@dataclass
class Proxy:
    """Represents a configured proxy object."""
    url: str
    label: str

    def to_playwright(self) -> Dict[str, str]:
        parsed = urlsplit(self.url)
        
        # Rebuild the URL without auth info for the 'server' field
        server_url = urlunsplit((parsed.scheme, f"{parsed.hostname}:{parsed.port}", "", "", ""))
        
        proxy_dict: Dict[str, str] = {"server": server_url}
        if parsed.username:
            proxy_dict["username"] = parsed.username
        if parsed.password:
            proxy_dict["password"] = parsed.password
            
        return proxy_dict

class JsonFileLoader:
    """Reload JSON only when the file changes on disk."""

    def __init__(self, path: Path, description: str) -> None:
        self.path = path
        self.description = description
        self._last_mtime: Optional[float] = None
        self._cache: Any = None

    def load(self) -> Any:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            if self._cache is not None:
                logging.warning("%s file missing at %s; continuing with previous data", self.description, self.path)
            else:
                logging.info("%s file not found at %s yet", self.description, self.path)
            return self._cache

        if self._last_mtime is not None and stat.st_mtime == self._last_mtime:
            return self._cache

        try:
            text = self.path.read_text(encoding="utf-8")
            data = json.loads(text) if text.strip() else []
        except json.JSONDecodeError as exc:
            logging.error("Failed to parse %s JSON: %s", self.description, exc)
            return self._cache

        self._last_mtime = stat.st_mtime
        self._cache = data
        logging.debug("Reloaded %s from %s (%s items)", self.description, self.path, _safe_len(data))
        return data


def _safe_len(data: Any) -> int:
    try:
        return len(data)
    except TypeError:
        return 1 if data else 0


def normalize_targets(raw_list: Any) -> List[Target]:
    if raw_list is None:
        return []
    targets: List[Target] = []
    for idx, entry in enumerate(raw_list):
        try:
            target = _coerce_target(entry)
        except ValueError as exc:
            logging.warning("Skipping target entry %s: %s", idx, exc)
            continue
        if target:
            targets.append(target)
    return targets


def _coerce_target(entry: Any) -> Optional[Target]:
    if isinstance(entry, str):
        entry = entry.strip()
        if not entry:
            raise ValueError("empty URL")
        return Target(url=entry)

    if not isinstance(entry, dict):
        raise ValueError(f"unsupported target format: {type(entry)}")

    if entry.get("enabled") is False:
        return None

    url = str(entry.get("url", "")).strip()
    if not url:
        raise ValueError("missing url")

    name = entry.get("name") or None
    expect_status = entry.get("expect_status")
    stay_seconds = entry.get("stay_seconds")
    wait_until = entry.get("wait_until") or None
    timeout = entry.get("timeout")
    headers = entry.get("headers")
    referer = entry.get("referer") or None
    user_agent = entry.get("user_agent") or None
    screenshot_path = entry.get("screenshot") or None

    if expect_status is not None:
        try:
            expect_status = int(expect_status)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid expect_status: {exc}") from exc

    if stay_seconds is not None:
        try:
            stay_seconds = float(stay_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid stay_seconds: {exc}") from exc

    if timeout is not None:
        try:
            timeout = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid timeout: {exc}") from exc

    if headers is not None and not isinstance(headers, dict):
        raise ValueError("headers must be an object")

    if name:
        name = str(name).strip() or None

    return Target(
        url=url,
        name=name,
        expect_status=expect_status,
        stay_seconds=stay_seconds,
        wait_until=str(wait_until) if wait_until else None,
        timeout=timeout,
        headers={str(k): str(v) for k, v in headers.items()} if headers else None,
        referer=str(referer) if referer else None,
        user_agent=str(user_agent) if user_agent else None,
        screenshot_path=str(screenshot_path) if screenshot_path else None,
    )


def normalize_proxies(raw_list: Any) -> List[Proxy]:
    if raw_list is None:
        return []
    proxies: List[Proxy] = []
    for idx, entry in enumerate(raw_list):
        try:
            proxy = _coerce_proxy(entry)
        except ValueError as exc:
            logging.warning("Skipping proxy entry %s: %s", idx, exc)
            continue
        if proxy:
            proxies.append(proxy)
    return proxies


def _coerce_proxy(entry: Any) -> Optional[Proxy]:
    if entry is None:
        return None
    if isinstance(entry, str):
        return _parse_proxy_string(entry)
    if not isinstance(entry, dict):
        raise ValueError(f"unsupported proxy format: {type(entry)}")

    if entry.get("enabled") is False:
        return None

    value = entry.get("url") or entry.get("server")
    username = entry.get("username")
    password = entry.get("password")

    # If we have separate username/password, build the URL with auth
    if value and (username or password):
        # Parse the existing URL and add auth
        parsed = urlsplit(value)
        if not parsed.scheme:
            value = f"http://{value}"
            parsed = urlsplit(value)

        auth_part = ""
        if username:
            auth_part = f"{username}:{password or ''}@"

        value = f"{parsed.scheme}://{auth_part}{parsed.hostname}:{parsed.port or 80}{parsed.path}{parsed.query}"

    if not value:
        value = entry.get("https") or entry.get("http") or entry.get("all")

    if not value and "host" in entry and "port" in entry:
        scheme = entry.get("scheme", "http")
        host = str(entry["host"]).strip()
        port = str(entry["port"]).strip()
        auth = ""
        if username:
            auth = f"{username}:{password or ''}@"
        value = f"{scheme}://{auth}{host}:{port}"

    if not value:
        raise ValueError("proxy entry missing url/server")

    return _parse_proxy_string(value)


def _parse_proxy_string(raw: str) -> Proxy:
    raw = raw.strip()
    if not raw:
        raise ValueError("empty proxy string")
    if "://" not in raw:
        raw = f"http://{raw}"

    parsed = urlsplit(raw)
    if not parsed.hostname or not parsed.port:
        raise ValueError("proxy string must include host and port")

    server = f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
    username = parsed.username
    label = server
    if username:
        label = f"{parsed.scheme}://{username}:***@{parsed.hostname}:{parsed.port}"

    return Proxy(url=raw, label=label)


class PlaywrightRunner:
    def __init__(
        self,
        proxies_loader: JsonFileLoader,
        targets_loader: JsonFileLoader,
        sleep_between_requests: float,
        idle_sleep: float,
        max_attempts_per_target: int,
        randomize_targets: bool,
        headless: bool,
        goto_timeout: float,
        default_stay_seconds: float,
        wait_until: str,
        screenshot_dir: Optional[Path],
        default_user_agent: Optional[str],
    ) -> None:
        self.proxies_loader = proxies_loader
        self.targets_loader = targets_loader
        self.sleep_between_requests = sleep_between_requests
        self.idle_sleep = idle_sleep
        self.max_attempts_per_target = max_attempts_per_target
        self.randomize_targets = randomize_targets
        self.headless = headless
        self.goto_timeout = goto_timeout
        self.default_stay_seconds = default_stay_seconds
        self.wait_until = wait_until
        self.screenshot_dir = screenshot_dir
        self.default_user_agent = default_user_agent
        self.simulate_realistic_behavior = _env_bool("SIMULATE_REALISTIC_BEHAVIOR", False)  # أسرع افتراضيًا
        self.min_stay_seconds = _env_float("MIN_STAY_SECONDS", 2.0)  # أسرع افتراضيًا
        self.max_stay_seconds = _env_float("MAX_STAY_SECONDS", 5.0)  # أسرع افتراضيًا
        self.human_simulation_level = _env_int("HUMAN_SIMULATION_LEVEL", 1)  # أساسي افتراضيًا
        self._shutdown = False

    async def run(self) -> None:
        logging.info("Starting Playwright proxy runner loop")
        async with async_playwright() as playwright:
            while not self._shutdown:
                proxies_raw = self.proxies_loader.load()
                targets_raw = self.targets_loader.load()

                proxies = normalize_proxies(proxies_raw)
                targets = normalize_targets(targets_raw)

                if not proxies:
                    logging.warning("No proxies available. Sleeping for %.1fs", self.idle_sleep)
                    await self._sleep(self.idle_sleep)
                    continue

                if not targets:
                    logging.warning("No targets available. Sleeping for %.1fs", self.idle_sleep)
                    await self._sleep(self.idle_sleep)
                    continue

                if self.randomize_targets:
                    random.shuffle(targets)

                for target in targets:
                    if self._shutdown:
                        break
                    await self._process_target(playwright, target, proxies)
                    await self._sleep(self.sleep_between_requests)

        logging.info("Playwright proxy runner stopped")

    async def _process_target(self, playwright, target: Target, proxies: List[Proxy]) -> None:
        attempts = self.max_attempts_per_target if self.max_attempts_per_target > 0 else len(proxies)
        attempts = max(1, attempts)
        proxy_order = proxies.copy()
        random.shuffle(proxy_order)
        total_proxies = len(proxy_order)
        label = target.name or target.url

        for attempt in range(attempts):
            proxy = proxy_order[attempt % total_proxies]
            try:
                ok, status = await self._visit(playwright, target, proxy)
            except PlaywrightTimeoutError as exc:
                logging.warning("[%s] attempt %s/%s via %s timed out: %s", label, attempt + 1, attempts, proxy.label, exc)
                continue
            except PlaywrightError as exc:
                logging.warning("[%s] attempt %s/%s via %s failed: %s", label, attempt + 1, attempts, proxy.label, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                logging.warning("[%s] attempt %s/%s via %s failed: %s", label, attempt + 1, attempts, proxy.label, exc)
                continue

            if ok:
                logging.info("[%s] visited via %s -> %s", label, proxy.label, status if status is not None else "<no response>")
                return

            logging.warning("[%s] unexpected status %s via %s", label, status, proxy.label)

        logging.error("[%s] exhausted %s attempts without success", label, attempts)

    async def _visit(self, playwright, target: Target, proxy: Proxy) -> (bool, Optional[int]):
        browser = None
        context = None
        page = None
        try:
            browser = await playwright.chromium.launch(headless=self.headless, proxy=proxy.to_playwright())
            context_kwargs: Dict[str, Any] = {}
            if target.user_agent or self.default_user_agent:
                context_kwargs["user_agent"] = target.user_agent or self.default_user_agent

            # إعدادات أمريكية واقعية
            context_kwargs.update({
                'locale': 'en-US',  # اللغة الإنجليزية الأمريكية
                'timezone_id': 'America/New_York',  # المنطقة الزمنية الأمريكية
                'geolocation': {'latitude': 40.7128, 'longitude': -74.0060},  # نيويورك
                'permissions': ['geolocation']
            })
            
            context = await browser.new_context(**context_kwargs)

            if target.headers:
                await context.set_extra_http_headers(target.headers)

            page = await context.new_page()
            goto_kwargs: Dict[str, Any] = {"wait_until": target.wait_until or self.wait_until}
            timeout_seconds = target.timeout if target.timeout is not None else self.goto_timeout
            if timeout_seconds is not None:
                goto_kwargs["timeout"] = max(0, timeout_seconds) * 1000
            if target.referer:
                goto_kwargs["referer"] = target.referer

            response = await page.goto(target.url, **goto_kwargs)
            status = response.status if response else None

            # Inject anti-detection scripts before loading
            await self._inject_anti_detection(page)

            # Execute JavaScript and simulate real interactions
            await self._execute_realistic_interactions(page)

            # Simulate realistic user behavior if enabled
            if self.simulate_realistic_behavior:
                await self._simulate_realistic_behavior(page)

            if target.stay_seconds is not None:
                stay_seconds = target.stay_seconds
            elif self.simulate_realistic_behavior:
                # Dynamic stay time based on content and realistic behavior
                stay_seconds = random.uniform(self.min_stay_seconds, self.max_stay_seconds)
            else:
                stay_seconds = self.default_stay_seconds
            if stay_seconds and stay_seconds > 0:
                await asyncio.sleep(stay_seconds)

            if target.screenshot_path or self.screenshot_dir:
                screenshot_target = target.screenshot_path
                if not screenshot_target and self.screenshot_dir:
                    screenshot_target = str(self.screenshot_dir / _screenshot_name(target))
                if screenshot_target:
                    await page.screenshot(path=screenshot_target, full_page=True)

            if target.expect_status is not None:
                return status == target.expect_status, status
            if status is None:
                return True, status
            return status < 400, status
        finally:
            # Always cleanup resources even if an error occurs
            if page:
                try:
                    await page.close()
                except Exception:
                    pass
            if context:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser:
                try:
                    await browser.close()
                except Exception:
                    pass

    async def _inject_anti_detection(self, page) -> None:
        """Inject anti-detection scripts to make the browser appear more human."""
        try:
            # Add a small delay to make the initial page load look more natural
            await asyncio.sleep(random.uniform(0.5, 1.5))

            # Simulate user-like mouse movements
            await self._basic_simulation(page)

            # Simulate user-like scrolling
            await self._continuous_scroll(page)

            # Simulate user-like interaction with elements
            await self._simulate_interaction_with_elements(page)

            # Simulate user-like page navigation (back/forward)
            await self._simulate_page_navigation(page)

        except Exception as e:
            logging.warning("Failed to inject anti-detection scripts: %s", e)

    async def _execute_realistic_interactions(self, page) -> None:
        """Execute realistic JavaScript interactions to make the page look more dynamic."""
        try:
            # Simulate user-like page loading and initial pause
            await asyncio.sleep(random.uniform(1.5, 4.0))

            # Add some realistic initial interactions
            await self._initial_page_interactions(page)

            # Simulate reading and engagement based on content
            await self._simulate_reading_behavior(page)

            # Advanced mouse movements that look human
            await self._advanced_mouse_simulation(page)

            # Simulate attention patterns (focus/unfocus)
            await self._simulate_attention_patterns(page)

            # Final engagement before leaving
            await self._final_engagement(page)

        except Exception as e:
            logging.warning("Failed to execute realistic interactions: %s", e)

    async def _simulate_realistic_behavior(self, page) -> None:
        """Simulate realistic user behavior to make visits appear more natural."""
        try:
            if self.human_simulation_level == 1:
                # Basic simulation - simple mouse movements
                await self._basic_simulation(page)
            elif self.human_simulation_level == 2:
                # Advanced simulation - comprehensive human behavior
                await self._advanced_simulation(page)
            else:  # Level 3 - Ultra realistic
                # Ultra realistic simulation with complex patterns
                await self._ultra_realistic_simulation(page)

        except Exception as e:
            # If anything fails, do minimal simulation
            try:
                await asyncio.sleep(random.uniform(2.0, 5.0))
                viewport = page.viewport_size
                if viewport:
                    await page.mouse.move(random.randint(100, viewport['width']-100), random.randint(100, viewport['height']-100))
                    await asyncio.sleep(random.uniform(0.5, 1.5))
            except:
                pass

    async def _basic_simulation(self, page) -> None:
        """Basic human-like simulation."""
        await asyncio.sleep(random.uniform(2.0, 5.0))

        # Simple mouse movements
        viewport = page.viewport_size
        if viewport:
            for _ in range(random.randint(2, 4)):
                x = random.randint(50, viewport['width'] - 50)
                y = random.randint(50, viewport['height'] - 50)
                await page.mouse.move(x, y)
                await asyncio.sleep(random.uniform(0.2, 0.8))

        # Simple scrolling
        for _ in range(random.randint(1, 3)):
            await page.evaluate(f"window.scrollBy(0, {random.randint(200, 500)})")
            await asyncio.sleep(random.uniform(1.0, 3.0))

    async def _advanced_simulation(self, page) -> None:
        """Advanced human-like simulation."""
        # Simulate human-like page loading and initial pause
        await asyncio.sleep(random.uniform(1.5, 4.0))

        # Add some realistic initial interactions
        await self._initial_page_interactions(page)

        # Simulate reading and engagement based on content
        await self._simulate_reading_behavior(page)

        # Advanced mouse movements that look human
        await self._advanced_mouse_simulation(page)

        # Simulate attention patterns (focus/unfocus)
        await self._simulate_attention_patterns(page)

        # Final engagement before leaving
        await self._final_engagement(page)

    async def _ultra_realistic_simulation(self, page) -> None:
        """Ultra realistic simulation with complex human patterns."""
        # Extended initial pause with realistic timing
        await asyncio.sleep(random.uniform(2.0, 6.0))

        # Complex initial scanning behavior
        await self._ultra_initial_scan(page)

        # Deep content analysis and reading simulation
        await self._deep_reading_simulation(page)

        # Highly realistic mouse movements with personality
        await self._personality_driven_mouse(page)

        # Advanced attention and distraction patterns
        await self._complex_attention_patterns(page)

        # Sophisticated final interactions
        await self._sophisticated_final_engagement(page)

    async def _initial_page_interactions(self, page) -> None:
        """Initial interactions that humans do when loading a page."""
        # Simulate quick scan of page layout
        await asyncio.sleep(random.uniform(0.8, 2.0))

        # Move mouse to random positions as if scanning
        viewport = page.viewport_size
        if viewport:
            # Quick, erratic movements like scanning
            for _ in range(random.randint(2, 4)):
                x = random.randint(50, viewport['width'] - 50)
                y = random.randint(50, viewport['height'] - 50)
                await page.mouse.move(x, y)
                await asyncio.sleep(random.uniform(0.1, 0.3))

    async def _simulate_reading_behavior(self, page) -> None:
        """Simulate realistic reading patterns."""
        try:
            # Get page content info
            page_info = await page.evaluate("""
                () => {
                    const headings = document.querySelectorAll('h1, h2, h3, h4').length;
                    const paragraphs = document.querySelectorAll('p').length;
                    const images = document.querySelectorAll('img').length;
                    const links = document.querySelectorAll('a').length;
                    const textLength = document.body.innerText.length;

                    return {
                        headings,
                        paragraphs,
                        images,
                        links,
                        textLength,
                        hasContent: textLength > 100
                    };
                }
            """)

            if page_info['hasContent']:
                # Simulate reading time based on content complexity
                base_time = min(page_info['textLength'] / 1000, 20)  # 1000 chars = ~1 minute
                complexity_factor = 1 + (page_info['headings'] * 0.1) + (page_info['images'] * 0.2)
                reading_time = base_time * complexity_factor

                # Add some pauses during "reading"
                total_time = 0
                while total_time < reading_time:
                    chunk_time = random.uniform(3.0, 8.0)
                    await asyncio.sleep(min(chunk_time, reading_time - total_time))

                    # Sometimes pause and look around during reading
                    if random.random() < 0.3:  # 30% chance
                        viewport = page.viewport_size
                        if viewport:
                            x = random.randint(100, viewport['width'] - 100)
                            y = random.randint(100, viewport['height'] - 100)
                            await page.mouse.move(x, y)
                            await asyncio.sleep(random.uniform(0.5, 1.5))

                    total_time += chunk_time

        except Exception:
            # Fallback reading simulation
            await asyncio.sleep(random.uniform(4.0, 12.0))

    async def _advanced_mouse_simulation(self, page) -> None:
        """Advanced human-like mouse movements."""
        viewport = page.viewport_size
        if not viewport:
            return

        # Start from a realistic position (usually top-left area)
        current_x = random.randint(50, min(300, viewport['width'] - 50))
        current_y = random.randint(50, min(200, viewport['height'] - 50))

        # Multiple movement patterns
        for _ in range(random.randint(4, 10)):
            # Choose movement type
            movement_type = random.choice(['smooth', 'jerky', 'curved', 'direct'])

            target_x = random.randint(20, viewport['width'] - 20)
            target_y = random.randint(20, viewport['height'] - 20)

            if movement_type == 'smooth':
                await self._smooth_mouse_move(page, current_x, current_y, target_x, target_y)
            elif movement_type == 'jerky':
                await self._jerky_mouse_move(page, current_x, current_y, target_x, target_y)
            elif movement_type == 'curved':
                await self._curved_mouse_move(page, current_x, current_y, target_x, target_y)
            else:  # direct
                await page.mouse.move(target_x, target_y)
                await asyncio.sleep(random.uniform(0.1, 0.3))

            current_x, current_y = target_x, target_y

            # Pause between movements
            await asyncio.sleep(random.uniform(0.3, 1.2))

    async def _smooth_mouse_move(self, page, start_x, start_y, end_x, end_y):
        """Smooth, natural mouse movement."""
        distance = ((end_x - start_x) ** 2 + (end_y - start_y) ** 2) ** 0.5
        steps = max(15, min(40, int(distance / 8)))  # More steps for longer distances

        for step in range(steps + 1):
            progress = step / steps
            # Ease-in-out function for natural acceleration
            eased_progress = 0.5 - 0.5 * (1 - progress * 2) ** 3 if progress < 0.5 else 0.5 + 0.5 * (progress * 2 - 1) ** 3

            x = start_x + (end_x - start_x) * eased_progress
            y = start_y + (end_y - start_y) * eased_progress

            await page.mouse.move(x, y)

            # Variable speed based on progress
            if step < steps * 0.2 or step > steps * 0.8:  # Slow at start and end
                delay = random.uniform(0.02, 0.08)
            else:  # Fast in middle
                delay = random.uniform(0.01, 0.04)

            await asyncio.sleep(delay)

    async def _jerky_mouse_move(self, page, start_x, start_y, end_x, end_y):
        """Jerky movements like distracted users."""
        # Break movement into segments
        segments = random.randint(2, 4)
        points = [(start_x, start_y)]

        for i in range(segments):
            # Add intermediate points with some randomness
            progress = (i + 1) / segments
            base_x = start_x + (end_x - start_x) * progress
            base_y = start_y + (end_y - start_y) * progress

            # Add randomness
            offset_x = random.uniform(-30, 30)
            offset_y = random.uniform(-30, 30)

            points.append((base_x + offset_x, base_y + offset_y))

        points.append((end_x, end_y))

        # Move through all points
        for i in range(len(points) - 1):
            await self._smooth_mouse_move(page, points[i][0], points[i][1], points[i+1][0], points[i+1][1])
            if random.random() < 0.3:  # Sometimes pause
                await asyncio.sleep(random.uniform(0.1, 0.5))

    async def _curved_mouse_move(self, page, start_x, start_y, end_x, end_y):
        """Curved mouse movement with bezier-like curves."""
        # Create control points for bezier curve
        mid_x = (start_x + end_x) / 2 + random.uniform(-100, 100)
        mid_y = (start_y + end_y) / 2 + random.uniform(-100, 100)

        steps = random.randint(20, 35)

        for step in range(steps + 1):
            t = step / steps
            # Quadratic bezier formula
            x = (1 - t) ** 2 * start_x + 2 * (1 - t) * t * mid_x + t ** 2 * end_x
            y = (1 - t) ** 2 * start_y + 2 * (1 - t) * t * mid_y + t ** 2 * end_y

            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.015, 0.045))

    async def _simulate_attention_patterns(self, page) -> None:
        """Simulate attention span and focus patterns."""
        # Sometimes simulate losing focus (looking away)
        if random.random() < 0.25:  # 25% chance
            # Move mouse to edge of screen like switching windows
            viewport = page.viewport_size
            if viewport:
                edge_x = random.choice([10, viewport['width'] - 10])
                edge_y = random.randint(10, viewport['height'] - 10)
                await page.mouse.move(edge_x, edge_y)
                await asyncio.sleep(random.uniform(2.0, 5.0))  # Long pause

                # Come back to content
                content_x = random.randint(100, viewport['width'] - 100)
                content_y = random.randint(100, viewport['height'] - 100)
                await page.mouse.move(content_x, content_y)

        # Scroll behavior that mimics attention
        scroll_patterns = ['continuous', 'stop_and_go', 'quick_scan']
        pattern = random.choice(scroll_patterns)

        if pattern == 'continuous':
            await self._continuous_scroll(page)
        elif pattern == 'stop_and_go':
            await self._stop_and_go_scroll(page)
        else:
            await self._quick_scan_scroll(page)

    async def _continuous_scroll(self, page):
        """Continuous, natural scrolling."""
        for _ in range(random.randint(2, 5)):
            scroll_amount = random.randint(200, 600)
            scroll_time = random.uniform(1.0, 3.0)
            await self._smooth_scroll(page, scroll_amount, scroll_time)
            await asyncio.sleep(random.uniform(1.0, 3.0))

    async def _stop_and_go_scroll(self, page):
        """Scroll with pauses to read."""
        for _ in range(random.randint(3, 6)):
            scroll_amount = random.randint(150, 400)
            await page.evaluate(f"window.scrollBy(0, {scroll_amount})")
            await asyncio.sleep(random.uniform(2.0, 6.0))  # Long pause to read

    async def _quick_scan_scroll(self, page):
        """Quick scanning behavior."""
        for _ in range(random.randint(4, 8)):
            scroll_amount = random.randint(300, 800)
            await page.evaluate(f"window.scrollBy(0, {scroll_amount})")
            await asyncio.sleep(random.uniform(0.3, 1.0))

    async def _final_engagement(self, page) -> None:
        """Final interactions before leaving."""
        # Last minute of engagement
        viewport = page.viewport_size
        if viewport:
            # Move to a final position
            final_x = random.randint(200, viewport['width'] - 200)
            final_y = random.randint(200, viewport['height'] - 200)
            await page.mouse.move(final_x, final_y)
            await asyncio.sleep(random.uniform(0.5, 2.0))

        # Sometimes hover over something one last time
        if random.random() < 0.4:
            try:
                # Find a random element to hover
                elements = await page.query_selector_all('a, button, img, h1, h2, h3')
                if elements:
                    element = random.choice(elements)
                    bbox = await element.bounding_box()
                    if bbox:
                        await page.mouse.move(
                            bbox['x'] + bbox['width'] / 2,
                            bbox['y'] + bbox['height'] / 2
                        )
                        await asyncio.sleep(random.uniform(0.8, 2.5))
            except:
                pass

    async def _ultra_initial_scan(self, page) -> None:
        """Ultra realistic initial page scanning."""
        viewport = page.viewport_size
        if not viewport:
            return

        # Foveal vision simulation - humans focus on center first
        center_x, center_y = viewport['width'] // 2, viewport['height'] // 2

        # Quick flicks to different areas of interest
        interest_areas = [
            (center_x, center_y),  # Center focus
            (center_x - 100, center_y - 50),  # Slightly left-up
            (center_x + 100, center_y + 50),  # Slightly right-down
            (random.randint(50, viewport['width']-50), random.randint(50, viewport['height']-50)),  # Random point
        ]

        for x, y in interest_areas:
            # Ballistic movement to interest area
            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.05, 0.15))  # Very quick

            # Micro-adjustments simulating focus
            for _ in range(random.randint(1, 3)):
                micro_x = x + random.uniform(-10, 10)
                micro_y = y + random.uniform(-10, 10)
                await page.mouse.move(micro_x, micro_y)
                await asyncio.sleep(random.uniform(0.1, 0.3))

    async def _deep_reading_simulation(self, page) -> None:
        """Deep content analysis and realistic reading."""
        try:
            content_analysis = await page.evaluate("""
                () => {
                    const textElements = document.querySelectorAll('p, h1, h2, h3, h4, h5, h6, article, section');
                    let totalWords = 0;
                    let readingElements = [];

                    textElements.forEach(el => {
                        const text = el.textContent.trim();
                        if (text.length > 50) {
                            const words = text.split(/\s+/).length;
                            totalWords += words;
                            readingElements.push({
                                element: el,
                                words: words,
                                text: text.substring(0, 200) + '...'
                            });
                        }
                    });

                    return {
                        totalWords,
                        readingElements: readingElements.length,
                        hasLongContent: totalWords > 300,
                        complexity: readingElements.length > 5 ? 'high' : readingElements.length > 2 ? 'medium' : 'low'
                    };
                }
            """)

            # Adaptive reading time based on content complexity
            base_time = min(content_analysis['totalWords'] / 250, 25)  # 250 wpm realistic reading

            if content_analysis['complexity'] == 'high':
                reading_time = base_time * random.uniform(1.2, 1.8)
            elif content_analysis['complexity'] == 'medium':
                reading_time = base_time * random.uniform(0.9, 1.3)
            else:
                reading_time = base_time * random.uniform(0.6, 1.0)

            # Realistic reading with pauses and regressions
            total_read = 0
            while total_read < reading_time:
                chunk_time = random.uniform(4.0, 12.0)
                actual_chunk = min(chunk_time, reading_time - total_read)

                await asyncio.sleep(actual_chunk)

                # Simulate reading regressions (going back to re-read)
                if random.random() < 0.15:  # 15% chance
                    regression_time = random.uniform(1.0, 3.0)
                    await asyncio.sleep(regression_time)

                # Sometimes pause to think or get distracted
                if random.random() < 0.1:  # 10% chance
                    pause_time = random.uniform(2.0, 8.0)
                    await asyncio.sleep(pause_time)

                total_read += chunk_time

        except Exception:
            # Fallback reading simulation
            await asyncio.sleep(random.uniform(6.0, 18.0))

    async def _personality_driven_mouse(self, page) -> None:
        """Mouse movements that reflect different personality types."""
        viewport = page.viewport_size
        if not viewport:
            return

        # Choose a "personality" for this visit
        personality = random.choice(['focused', 'curious', 'distracted', 'methodical'])

        if personality == 'focused':
            await self._focused_mouse_behavior(page, viewport)
        elif personality == 'curious':
            await self._curious_mouse_behavior(page, viewport)
        elif personality == 'distracted':
            await self._distracted_mouse_behavior(page, viewport)
        else:  # methodical
            await self._methodical_mouse_behavior(page, viewport)

    async def _focused_mouse_behavior(self, page, viewport) -> None:
        """Focused user - deliberate, purposeful movements."""
        for _ in range(random.randint(6, 12)):
            # Move to specific areas of interest
            target_areas = [
                (viewport['width'] * 0.5, viewport['height'] * 0.3),  # Header area
                (viewport['width'] * 0.7, viewport['height'] * 0.5),  # Content area
                (viewport['width'] * 0.3, viewport['height'] * 0.7),  # Lower content
            ]

            start_x, start_y = random.choice(target_areas)
            end_x, end_y = random.choice([area for area in target_areas if area != (start_x, start_y)])

            await self._smooth_mouse_move(page, start_x, start_y, end_x, end_y)
            await asyncio.sleep(random.uniform(0.8, 2.0))

    async def _curious_mouse_behavior(self, page, viewport) -> None:
        """Curious user - exploratory, jumping between areas."""
        current_x = random.randint(100, viewport['width'] - 100)
        current_y = random.randint(100, viewport['height'] - 100)

        for _ in range(random.randint(8, 15)):
            # Quick, curious movements to different areas
            target_x = random.randint(50, viewport['width'] - 50)
            target_y = random.randint(50, viewport['height'] - 50)

            # Sometimes direct jumps, sometimes curved
            if random.random() < 0.6:
                await page.mouse.move(target_x, target_y)
                await asyncio.sleep(random.uniform(0.1, 0.3))
            else:
                await self._curved_mouse_move(page, current_x, current_y, target_x, target_y)

            current_x, current_y = target_x, target_y

            # Pause to "examine" the new area
            await asyncio.sleep(random.uniform(0.5, 1.5))

    async def _distracted_mouse_behavior(self, page, viewport) -> None:
        """Distracted user - erratic movements, loses focus."""
        for _ in range(random.randint(10, 18)):
            # Random, distracted movements
            x = random.randint(20, viewport['width'] - 20)
            y = random.randint(20, viewport['height'] - 20)

            # Jerky, unfocused movement
            await self._jerky_mouse_move(page, x - random.randint(-50, 50), y - random.randint(-50, 50), x, y)

            # Long pauses simulating distraction
            if random.random() < 0.3:
                await asyncio.sleep(random.uniform(3.0, 8.0))
            else:
                await asyncio.sleep(random.uniform(0.3, 1.0))

    async def _methodical_mouse_behavior(self, page, viewport) -> None:
        """Methodical user - systematic, grid-like scanning."""
        # Divide screen into grid and scan systematically
        grid_cols = 4
        grid_rows = 3

        cell_width = viewport['width'] // grid_cols
        cell_height = viewport['height'] // grid_rows

        for row in range(grid_rows):
            for col in range(grid_cols):
                if random.random() < 0.7:  # Skip some cells
                    center_x = col * cell_width + cell_width // 2
                    center_y = row * cell_height + cell_height // 2

                    await page.mouse.move(center_x, center_y)
                    await asyncio.sleep(random.uniform(0.8, 2.0))

                    # Small adjustments within cell
                    for _ in range(random.randint(1, 3)):
                        micro_x = center_x + random.uniform(-cell_width//4, cell_width//4)
                        micro_y = center_y + random.uniform(-cell_height//4, cell_height//4)
                        await page.mouse.move(micro_x, micro_y)
                        await asyncio.sleep(random.uniform(0.2, 0.6))

    async def _complex_attention_patterns(self, page) -> None:
        """Complex attention patterns with realistic distractions."""
        # Multiple attention cycles
        for cycle in range(random.randint(2, 4)):
            # Focused attention period
            focused_time = random.uniform(8.0, 20.0)
            await asyncio.sleep(focused_time)

            # Distraction period
            if random.random() < 0.4:  # 40% chance of distraction
                distraction_type = random.choice(['tab_switch', 'minimize', 'long_pause', 'external_distraction'])

                if distraction_type == 'tab_switch':
                    # Simulate switching tabs
                    viewport = page.viewport_size
                    if viewport:
                        tab_bar_y = 30  # Approximate tab bar position
                        tab_x = random.randint(100, viewport['width'] - 100)
                        await page.mouse.move(tab_x, tab_bar_y)
                        await asyncio.sleep(random.uniform(0.5, 2.0))
                        # Stay "away" for a while
                        await asyncio.sleep(random.uniform(5.0, 15.0))
                        # Come back
                        content_x = random.randint(200, viewport['width'] - 200)
                        content_y = random.randint(200, viewport['height'] - 200)
                        await page.mouse.move(content_x, content_y)

                elif distraction_type == 'minimize':
                    # Move to minimize area
                    await page.mouse.move(10, 10)
                    await asyncio.sleep(random.uniform(0.3, 1.0))
                    await asyncio.sleep(random.uniform(10.0, 30.0))  # Long absence

                elif distraction_type == 'long_pause':
                    await asyncio.sleep(random.uniform(15.0, 45.0))  # Very long pause

                else:  # external_distraction
                    # Mouse moves to edge as if using another application
                    viewport = page.viewport_size
                    if viewport:
                        edge_x = random.choice([5, viewport['width'] - 5])
                        edge_y = random.randint(5, viewport['height'] - 5)
                        await page.mouse.move(edge_x, edge_y)
                        await asyncio.sleep(random.uniform(20.0, 60.0))  # Very long distraction

    async def _sophisticated_final_engagement(self, page) -> None:
        """Sophisticated final interactions before leaving."""
        # Decision making process simulation
        await asyncio.sleep(random.uniform(2.0, 5.0))

        # Sometimes final content scan
        if random.random() < 0.6:
            viewport = page.viewport_size
            if viewport:
                # Quick final scan of important areas
                final_points = [
                    (viewport['width'] * 0.5, viewport['height'] * 0.2),  # Top center
                    (viewport['width'] * 0.3, viewport['height'] * 0.5),  # Left center
                    (viewport['width'] * 0.7, viewport['height'] * 0.5),  # Right center
                    (viewport['width'] * 0.5, viewport['height'] * 0.8),  # Bottom center
                ]

                for x, y in final_points:
                    await page.mouse.move(x, y)
                    await asyncio.sleep(random.uniform(0.3, 0.8))

        # Final hover or interaction
        if random.random() < 0.4:
            try:
                # Find and interact with a meaningful element
                meaningful_selectors = [
                    'a[href]:not([href^="#"]):not([href^="javascript:"])',
                    'button:not([disabled])',
                    '.btn, .button, [role="button"]',
                    'input[type="search"], input[type="text"]'
                ]

                for selector in meaningful_selectors:
                    elements = await page.query_selector_all(selector)
                    if elements and len(elements) > 0:
                        element = random.choice(elements)
                        bbox = await element.bounding_box()
                        if bbox:
                            # Move to element with realistic approach
                            await self._smooth_mouse_move(page,
                                                        bbox['x'] + bbox['width'] / 2,
                                                        bbox['y'] + bbox['height'] / 2,
                                                        bbox['x'] + bbox['width'] / 2,
                                                        bbox['y'] + bbox['height'] / 2)
                            await asyncio.sleep(random.uniform(1.0, 3.0))

                            # Sometimes click (very low probability)
                            if random.random() < 0.08:  # 8% chance
                                try:
                                    await page.mouse.click(bbox['x'] + bbox['width'] / 2,
                                                         bbox['y'] + bbox['height'] / 2)
                                    await asyncio.sleep(random.uniform(1.0, 2.0))
                                    # Go back if navigated
                                    await page.go_back()
                                    await asyncio.sleep(random.uniform(2.0, 4.0))
                                except:
                                    pass
                        break

            except Exception:
                pass

        # Final contemplation pause
        await asyncio.sleep(random.uniform(1.5, 4.0))

    async def _simulate_interaction_with_elements(self, page) -> None:
        """Simulate realistic interaction with page elements."""
        try:
            # Try to interact with visible elements
            clickable_elements = await page.query_selector_all(
                'a, button, input[type="button"], input[type="submit"], [onclick]'
            )

            if clickable_elements and len(clickable_elements) > 0:
                # Interact with 0-2 random elements
                for _ in range(random.randint(0, 2)):
                    element = random.choice(clickable_elements)
                    try:
                        # Scroll element into view
                        await element.scroll_into_view_if_needed()
                        await asyncio.sleep(random.uniform(0.3, 0.8))

                        # Hover over element
                        bbox = await element.bounding_box()
                        if bbox:
                            await page.mouse.move(
                                bbox['x'] + bbox['width'] / 2,
                                bbox['y'] + bbox['height'] / 2
                            )
                            await asyncio.sleep(random.uniform(0.5, 1.5))
                    except Exception:
                        pass
        except Exception:
            pass

    async def _simulate_page_navigation(self, page) -> None:
        """Simulate page navigation like back/forward."""
        try:
            # Rarely navigate back (realistic behavior)
            if random.random() < 0.05:  # 5% chance
                can_go_back = await page.evaluate('window.history.length > 1')
                if can_go_back:
                    await page.go_back()
                    await asyncio.sleep(random.uniform(2.0, 5.0))
                    await page.go_forward()
        except Exception:
            pass

    async def _continuous_scroll(self, page) -> None:
        """Continuous scrolling simulation."""
        try:
            for _ in range(random.randint(2, 5)):
                scroll_amount = random.randint(200, 600)
                scroll_time = random.uniform(1.0, 3.0)
                await self._smooth_scroll(page, scroll_amount, scroll_time)
                await asyncio.sleep(random.uniform(1.0, 3.0))
        except Exception:
            pass

    async def _smooth_scroll(self, page, total_pixels: int, duration: float) -> None:
        """Smooth scrolling simulation."""
        try:
            steps = int(duration * 10)
            pixels_per_step = total_pixels / steps if steps > 0 else total_pixels

            for i in range(steps if steps > 0 else 1):
                scroll_amount = int(pixels_per_step)
                await page.evaluate(f"window.scrollBy(0, {scroll_amount})")
                if steps > 0:
                    await asyncio.sleep(duration / steps)
        except Exception:
            pass

    async def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        await asyncio.sleep(seconds)

    def stop(self) -> None:
        self._shutdown = True


def _screenshot_name(target: Target) -> str:
    safe_name = (target.name or target.url).replace("/", "_").replace(":", "-")
    return f"{safe_name}.png"


def configure_logging() -> None:
    logging_level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, logging_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(message)s",
    )


def install_signal_handlers(runner: PlaywrightRunner) -> None:
    def handle_signal(signum, _frame):
        logging.info("Received signal %s, shutting down...", signum)
        runner.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, AttributeError):
            pass


def main() -> None:
    configure_logging()

    proxies_file = Path(os.getenv("PROXIES_FILE", "proxies.json"))
    targets_file = Path(os.getenv("TARGETS_FILE", "targets.json"))

    screenshot_dir_env = os.getenv("SCREENSHOT_DIR")
    screenshot_dir = Path(screenshot_dir_env).expanduser() if screenshot_dir_env else None
    if screenshot_dir:
        screenshot_dir.mkdir(parents=True, exist_ok=True)

    runner = PlaywrightRunner(
        proxies_loader=JsonFileLoader(proxies_file, "proxies"),
        targets_loader=JsonFileLoader(targets_file, "targets"),
        sleep_between_requests=_env_float("SLEEP_BETWEEN_REQUESTS", 5.0),
        idle_sleep=_env_float("IDLE_SLEEP_SECONDS", 15.0),
        max_attempts_per_target=_env_int("MAX_ATTEMPTS_PER_TARGET", 3),
        randomize_targets=_env_bool("RANDOMIZE_TARGETS", True),
        headless=_env_bool("PLAYWRIGHT_HEADLESS", True),
        goto_timeout=_env_float("PLAYWRIGHT_GOTO_TIMEOUT", 30.0),
        default_stay_seconds=_env_float("PAGE_STAY_SECONDS", 5.0),
        wait_until=os.getenv("PLAYWRIGHT_WAIT_UNTIL", "networkidle"),
        screenshot_dir=screenshot_dir,
        default_user_agent=os.getenv("DEFAULT_USER_AGENT"),
    )

    install_signal_handlers(runner)

    try:
        asyncio.run(runner.run())
    except KeyboardInterrupt:
        runner.stop()
    except Exception:  # noqa: BLE001
        logging.exception("Fatal error in Playwright proxy runner")
        sys.exit(1)


if __name__ == "__main__":
    main()

