"""Minimal MCP.so list-page crawler used by the compact runner."""

import os
import subprocess
import time
from pathlib import Path

from selenium.webdriver.common.by import By


for _key in [
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "SOCKS_PROXY",
    "socks_proxy",
]:
    os.environ.pop(_key, None)


class McpsoCrawler:
    """Crawl MCP.so list pages and return detail-page candidates."""

    def __init__(self):
        self.chromedriver_path = self._find_chromedriver()
        self.chromedriver_port = 9570
        self.chromedriver_proc = None

    def _find_chromedriver(self):
        import shutil

        env_path = os.environ.get("CHROMEDRIVER_PATH")
        if env_path and Path(env_path).is_file():
            print(f"[MCP.so] Using chromedriver from CHROMEDRIVER_PATH: {env_path}")
            return env_path

        path_chromedriver = shutil.which("chromedriver")
        if path_chromedriver:
            print(f"[MCP.so] Found chromedriver in PATH: {path_chromedriver}")
            return path_chromedriver

        common_paths = [
            r"C:\chromedriver\chromedriver.exe",
            r"C:\Program Files\chromedriver\chromedriver.exe",
            r"C:\Program Files (x86)\chromedriver\chromedriver.exe",
            os.path.expanduser(r"~\AppData\Local\chromedriver.exe"),
            r".\chromedriver.exe",
            r".\chromedriver\chromedriver.exe",
        ]
        for path in common_paths:
            if Path(path).is_file():
                print(f"[MCP.so] Found chromedriver at: {path}")
                return path

        print("[MCP.so] Warning: chromedriver not found, will try automatic detection")
        return None

    def _start_chromedriver(self):
        if not self.chromedriver_path:
            self.chromedriver_path = self._find_chromedriver()
        if not self.chromedriver_path:
            raise RuntimeError("chromedriver not found. Set CHROMEDRIVER_PATH or add chromedriver to PATH.")

        env = os.environ.copy()
        for key in [
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "http_proxy",
            "https_proxy",
            "ALL_PROXY",
            "all_proxy",
            "SOCKS_PROXY",
            "socks_proxy",
            "NO_PROXY",
            "no_proxy",
        ]:
            env.pop(key, None)

        self.chromedriver_proc = subprocess.Popen(
            [self.chromedriver_path, f"--port={self.chromedriver_port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        time.sleep(2)

    def _stop_chromedriver(self):
        if not self.chromedriver_proc:
            return
        self.chromedriver_proc.terminate()
        try:
            self.chromedriver_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.chromedriver_proc.kill()
        self.chromedriver_proc = None

    def crawl_page(self, driver, page_num: int) -> list:
        url = "https://mcp.so/servers" if page_num == 1 else f"https://mcp.so/servers?page={page_num}"
        driver.get(url)
        time.sleep(2)

        servers = []
        seen_urls = set()
        for link in driver.find_elements(By.TAG_NAME, "a"):
            try:
                href = link.get_attribute("href") or ""
                if "/server/" not in href or "mcp.so" not in href:
                    continue

                path_parts = href.split("/server/", 1)[1].split("/")
                if len(path_parts) < 2 or not path_parts[1]:
                    continue

                slug, author = path_parts[0], path_parts[1]
                if not slug or not author or href in seen_urls:
                    continue

                seen_urls.add(href)
                lines = [line.strip() for line in link.text.split("\n") if line.strip()]
                servers.append(
                    {
                        "name": lines[0] if lines else slug,
                        "description": lines[1] if len(lines) > 1 else "",
                        "slug": slug,
                        "author": author,
                        "detail_url": href,
                        "source": "mcpso",
                    }
                )
            except Exception:
                continue

        return servers
