import json
import logging
import os
import random
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from requests import Response
from requests.exceptions import RequestException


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
    method: str = "GET"
    headers: Optional[Dict[str, str]] = None
    params: Optional[Dict[str, Any]] = None
    data: Optional[Any] = None
    json_body: Optional[Any] = None
    name: Optional[str] = None
    expect_status: Optional[int] = None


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
        logging.info("Reloaded %s from %s (%s items)", self.description, self.path, _safe_len(data))
        return data


def _safe_len(data: Any) -> int:
    try:
        return len(data)
    except TypeError:
        return 1 if data else 0


def normalize_proxies(raw_list: Any) -> List[Dict[str, str]]:
    if raw_list is None:
        return []
    proxies: List[Dict[str, str]] = []
    for idx, entry in enumerate(raw_list):
        try:
            prox = _coerce_proxy(entry)
        except ValueError as exc:
            logging.warning("Skipping proxy entry %s: %s", idx, exc)
            continue
        if prox:
            proxies.append(prox)
    return proxies


def _coerce_proxy(entry: Any) -> Optional[Dict[str, str]]:
    if entry is None:
        return None
    if isinstance(entry, str):
        entry = entry.strip()
        if not entry:
            raise ValueError("empty string")
        return {"http": entry, "https": entry}
    if not isinstance(entry, dict):
        raise ValueError(f"unsupported proxy format: {type(entry)}")

    lower_keys = {str(k).lower(): v for k, v in entry.items() if v}
    if lower_keys.get("enabled") is False:
        return None

    if "url" in lower_keys:
        url = str(lower_keys["url"]).strip()
        if not url:
            raise ValueError("proxy url missing")
        return {"http": url, "https": url}

    proxies: Dict[str, str] = {}
    if "all" in lower_keys:
        url = str(lower_keys["all"]).strip()
        proxies["http"] = url
        proxies["https"] = url
    for key in ("http", "https"):
        if key in lower_keys:
            proxies[key] = str(lower_keys[key]).strip()

    if not proxies:
        raise ValueError("proxy dict missing http/https/url/all fields")

    return proxies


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

    method = str(entry.get("method", "GET")).strip().upper() or "GET"
    headers = entry.get("headers")
    params = entry.get("params")
    data = entry.get("data")
    json_body = entry.get("json")
    name = entry.get("name") or None
    expect_status = entry.get("expect_status")

    if headers is not None and not isinstance(headers, dict):
        raise ValueError("headers must be an object")
    if params is not None and not isinstance(params, dict):
        raise ValueError("params must be an object")

    if expect_status is not None:
        try:
            expect_status = int(expect_status)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid expect_status: {exc}") from exc

    name = str(name).strip() if name else None

    return Target(
        url=url,
        method=method,
        headers={str(k): str(v) for k, v in headers.items()} if headers else None,
        params=params,
        data=data,
        json_body=json_body,
        name=name,
        expect_status=expect_status,
    )


class ProxyRunner:
    def __init__(
        self,
        proxies_loader: JsonFileLoader,
        targets_loader: JsonFileLoader,
        request_timeout: float,
        sleep_between_requests: float,
        idle_sleep: float,
        max_attempts_per_target: int,
        randomize_targets: bool,
    ) -> None:
        self.proxies_loader = proxies_loader
        self.targets_loader = targets_loader
        self.request_timeout = request_timeout
        self.sleep_between_requests = sleep_between_requests
        self.idle_sleep = idle_sleep
        self.max_attempts_per_target = max_attempts_per_target
        self.randomize_targets = randomize_targets
        self.session = requests.Session()
        user_agent = os.getenv("DEFAULT_USER_AGENT", "ProxyRunner/1.0")
        self.session.headers.update({"User-Agent": user_agent})
        self._shutdown = False

    def run_forever(self) -> None:
        logging.info("Starting proxy runner loop")
        while not self._shutdown:
            proxies_raw = self.proxies_loader.load()
            targets_raw = self.targets_loader.load()

            proxies = normalize_proxies(proxies_raw)
            targets = normalize_targets(targets_raw)

            if not proxies:
                logging.warning("No proxies available. Sleeping for %.1fs", self.idle_sleep)
                self._sleep(self.idle_sleep)
                continue

            if not targets:
                logging.warning("No targets available. Sleeping for %.1fs", self.idle_sleep)
                self._sleep(self.idle_sleep)
                continue

            if self.randomize_targets:
                random.shuffle(targets)

            for target in targets:
                if self._shutdown:
                    break
                self._process_target(target, proxies)
                self._sleep(self.sleep_between_requests)

        logging.info("Proxy runner stopped")

    def _process_target(self, target: Target, proxies: List[Dict[str, str]]) -> None:
        attempts = self.max_attempts_per_target if self.max_attempts_per_target > 0 else len(proxies)
        attempts = max(1, attempts)
        proxy_order = proxies.copy()
        random.shuffle(proxy_order)
        total_proxies = len(proxy_order)

        for attempt in range(attempts):
            proxy = proxy_order[attempt % total_proxies]
            label = target.name or target.url
            try:
                response = self._send_request(target, proxy)
            except RequestException as exc:
                logging.warning("[%s] attempt %s/%s via %s failed: %s", label, attempt + 1, attempts, _proxy_label(proxy), exc)
                continue

            if self._response_ok(target, response):
                logging.info("[%s] %s %s via %s -> %s", label, target.method, target.url, _proxy_label(proxy), response.status_code)
                return

            logging.warning(
                "[%s] unexpected status %s via %s", label, response.status_code, _proxy_label(proxy)
            )

        logging.error("[%s] exhausted %s attempts without success", target.name or target.url, attempts)

    def _send_request(self, target: Target, proxy: Dict[str, str]) -> Response:
        return self.session.request(
            target.method,
            target.url,
            headers=target.headers,
            params=target.params,
            data=target.data,
            json=target.json_body,
            timeout=self.request_timeout,
            proxies=proxy,
        )

    @staticmethod
    def _response_ok(target: Target, response: Response) -> bool:
        if target.expect_status is not None:
            return response.status_code == target.expect_status
        return response.status_code < 400

    def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        end_time = time.time() + seconds
        while not self._shutdown and time.time() < end_time:
            time.sleep(min(1.0, end_time - time.time()))

    def stop(self) -> None:
        self._shutdown = True


def _proxy_label(proxy: Dict[str, str]) -> str:
    url = proxy.get("http") or proxy.get("https") or "<unknown>"
    return url


def configure_logging() -> None:
    logging_level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, logging_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(message)s",
    )


def install_signal_handlers(runner: ProxyRunner) -> None:
    def handle_signal(signum, _frame):
        logging.info("Received signal %s, shutting down...", signum)
        runner.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, AttributeError):
            # Some platforms (e.g. Windows) have limited signal support
            pass


def main() -> None:
    configure_logging()

    proxies_file = Path(os.getenv("PROXIES_FILE", "proxies.json"))
    targets_file = Path(os.getenv("TARGETS_FILE", "targets.json"))

    proxies_loader = JsonFileLoader(proxies_file, "proxies")
    targets_loader = JsonFileLoader(targets_file, "targets")

    runner = ProxyRunner(
        proxies_loader=proxies_loader,
        targets_loader=targets_loader,
        request_timeout=_env_float("REQUEST_TIMEOUT", 20.0),
        sleep_between_requests=_env_float("SLEEP_BETWEEN_REQUESTS", 5.0),
        idle_sleep=_env_float("IDLE_SLEEP_SECONDS", 15.0),
        max_attempts_per_target=_env_int("MAX_ATTEMPTS_PER_TARGET", 3),
        randomize_targets=_env_bool("RANDOMIZE_TARGETS", True),
    )

    install_signal_handlers(runner)

    try:
        runner.run_forever()
    except KeyboardInterrupt:
        runner.stop()
    except Exception:
        logging.exception("Fatal error in proxy runner")
        sys.exit(1)


if __name__ == "__main__":
    main()

