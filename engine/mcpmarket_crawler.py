"""
MCP Market Crawler - Crawl mcpmarket.com/server
Features:
- Resume capability: saves progress and can continue from where it stopped
- Anti-403: ultra-slow crawling with random delays
- Auto-retry on 403/429 with exponential backoff
"""
import json
import os
import subprocess
import time
import re
import random
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

# Clear proxy env vars
for _key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
             'ALL_PROXY', 'all_proxy', 'SOCKS_PROXY', 'socks_proxy']:
    os.environ.pop(_key, None)

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By


class McpmarketCrawler:
    """Crawler for mcpmarket.com/server with resume capability"""
    
    def __init__(self):
        self.output_dir = Path("mcp_servers/mcpmarket")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.chromedriver_path = self._find_chromedriver()
        self.chromedriver_port = 9571
        self.chromedriver_proc = None
        
        # State file for resume capability
        self.state_file = self.output_dir / ".crawler_state.json"
        
        # Anti-detection delays (in seconds)
        self.initial_load_delay = 8  # 页面初始加载等待
        self.scroll_delay = 3        # 每次滚动后等待
        self.detail_load_delay = 5   # 详情页加载等待
        self.between_detail_delay = (4, 8)  # 两个详情页之间的随机延迟范围
        self.cooldown_on_403 = 300   # 遇到403后冷却5分钟
        self.max_retries = 3         # 每个页面最大重试次数
    

    def _get_chrome_options(self):
        """Get Chrome options for headless browsing"""
        from selenium.webdriver.chrome.options import Options
        chrome_options = Options()
        chrome_options.add_argument('--headless')
        chrome_options.add_argument('--no-sandbox')
        chrome_options.add_argument('--disable-dev-shm-usage')
        chrome_options.add_argument('--disable-blink-features=AutomationControlled')
        chrome_options.add_argument('--disable-infobars')
        chrome_options.add_argument('--window-size=1920,1080')
        chrome_options.add_argument('--start-maximized')
        chrome_options.add_argument('--disable-gpu')
        chrome_options.add_argument('--disable-extensions')
        chrome_options.add_argument('--disable-popup-blocking')
        chrome_options.add_argument('--disable-notifications')
        chrome_options.add_argument('--lang=en-US')
        chrome_options.add_argument('--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
        return chrome_options

    def _find_chromedriver(self):
        """Find chromedriver path from env var or common locations"""
        import shutil

        # 1. Check environment variable first
        env_path = os.environ.get('CHROMEDRIVER_PATH')
        if env_path and Path(env_path).is_file():
            print(f"[MCP Market] Using chromedriver from CHROMEDRIVER_PATH: {env_path}")
            return env_path

        # 2. Check if chromedriver is in PATH
        path_chromedriver = shutil.which('chromedriver')
        if path_chromedriver:
            print(f"[MCP Market] Found chromedriver in PATH: {path_chromedriver}")
            return path_chromedriver

        # 3. Check common Windows locations
        common_paths = [
            r'C:\chromedriver\chromedriver.exe',
            r'C:\Program Files\chromedriver.exe',
            os.path.expanduser(r'~\AppData\Local\chromedriver.exe'),
            # macOS
            "/Users/ghc/Downloads/chromedriver-mac-arm64/chromedriver",
            "/usr/local/bin/chromedriver",
            "/opt/homebrew/bin/chromedriver",
            # Linux
            "/usr/bin/chromedriver",
            "./chromedriver",
            "./chromedriver-linux64/chromedriver",
        ]

        for path in common_paths:
            if Path(path).is_file():
                print(f"[MCP Market] Found chromedriver at: {path}")
                return path

        # 4. Return None and let the caller handle the fallback
        print("[MCP Market] Warning: chromedriver not found, will try automatic detection")
        return None
    
    def _random_delay(self, min_sec=None, max_sec=None):
        """Sleep for a random duration to simulate human behavior"""
        if min_sec is None:
            min_sec, max_sec = self.between_detail_delay
        delay = random.uniform(min_sec, max_sec)
        time.sleep(delay)
        return delay
    
    def _load_state(self):
        """Load previous crawling state if exists"""
        if self.state_file.exists():
            with open(self.state_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {
            'phase': 'list',  # 'list' or 'details'
            'servers': [],
            'current_index': 0,
            'failed_slugs': [],
            'started_at': datetime.now().isoformat()
        }
    
    def _save_state(self, state):
        """Save current crawling state"""
        state['updated_at'] = datetime.now().isoformat()
        with open(self.state_file, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    
    def _save_progress_json(self, servers, suffix="progress"):
        """Save intermediate results"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M")
        output_file = self.output_dir / f"mcpmarket_{suffix}_{timestamp}.json"
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump({
                'source': 'mcpmarket',
                'total_count': len(servers),
                'saved_at': datetime.now().isoformat(),
                'servers': servers
            }, f, ensure_ascii=False, indent=2)
        return output_file
    
    def _is_403_or_blocked(self, driver, html=None):
        """Check if we're being blocked"""
        if html is None:
            html = driver.page_source
        title = driver.title if hasattr(driver, 'title') else ''
        return (
            'Forbidden' in html or 
            title == '403: Forbidden' or
            '403' in title or
            'Access denied' in html or
            len(html) < 10000  # 403页面通常很短
        )
    
    def _start_chromedriver(self):
        """Start ChromeDriver manually"""
        # Check if chromedriver path is available
        if not self.chromedriver_path:
            print("[MCP Market] Warning: chromedriver path not found, trying automatic detection...")
            self.chromedriver_path = self._find_chromedriver()

        if not self.chromedriver_path:
            raise RuntimeError(
                "[MCP Market] chromedriver not found! Please:\n"
                "1. Install chromedriver and ensure it's in your PATH, OR\n"
                "2. Set CHROMEDRIVER_PATH environment variable to the chromedriver executable"
            )

        env = os.environ.copy()
        for key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
                    'ALL_PROXY', 'all_proxy', 'SOCKS_PROXY', 'socks_proxy',
                    'NO_PROXY', 'no_proxy']:
            env.pop(key, None)

        self.chromedriver_proc = subprocess.Popen(
            [self.chromedriver_path, f'--port={self.chromedriver_port}'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env
        )
        time.sleep(2)
    
    def _stop_chromedriver(self):
        """Stop ChromeDriver"""
        if self.chromedriver_proc:
            self.chromedriver_proc.terminate()
            try:
                self.chromedriver_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.chromedriver_proc.kill()
    
    def _extract_github_url(self, html):
        """Extract project GitHub URL from detail page HTML"""
        matches = re.findall(r'href="(https?://github\.com/[^"]+)"', html)
        repo_urls = []
        for url in matches:
            parsed = urlparse(url)
            path_parts = [p for p in parsed.path.split('/') if p]
            if len(path_parts) >= 2:
                repo_urls.append(url)
        return repo_urls[0] if repo_urls else None
    
    def _parse_star_count(self, star_text):
        """Parse star count from text like '14,280' or '1.2k' to integer"""
        if not star_text:
            return None
        try:
            # Remove commas and whitespace
            star_text = star_text.strip().replace(',', '').replace(' ', '')
            # Handle 'k' suffix
            if 'k' in star_text.lower():
                num = float(star_text.lower().replace('k', ''))
                return int(num * 1000)
            # Handle 'm' suffix
            if 'm' in star_text.lower():
                num = float(star_text.lower().replace('m', ''))
                return int(num * 1000000)
            return int(star_text)
        except (ValueError, TypeError):
            return None
    
    def _extract_detail_info(self, driver, server):
        """Extract detailed information from the server detail page"""
        html = driver.page_source
        info = {'github_url': None, 'description': None, 'github_stars': None, 'categories': []}
        
        # Extract GitHub URL
        info['github_url'] = self._extract_github_url(html)
        
        try:
            # Try to find description using stable page selectors.
            desc_elements = driver.find_elements(By.CSS_SELECTOR, 'p.text-base')
            if desc_elements:
                info['description'] = desc_elements[0].text.strip()
            
            # Try to find categories using stable page selectors.
            # Use more specific selector to avoid matching unrelated rounded elements
            cat_elements = driver.find_elements(By.CSS_SELECTOR, 'div.rounded-full')
            categories = []
            for elem in cat_elements:
                text = elem.text.strip()
                # Filter out empty text and common non-category elements
                if text and len(text) < 50 and text not in ['New', 'PRO', 'FREE', 'BETA']:
                    categories.append(text)
            info['categories'] = categories
            
            # Try to find GitHub stars - look for numbers near GitHub links
            github_links = driver.find_elements(By.CSS_SELECTOR, 'a[href*="github.com"]')
            for link in github_links:
                try:
                    # Get parent element and look for star count
                    parent = link.find_element(By.XPATH, '..')
                    parent_text = parent.text
                    if parent_text:
                        # Match patterns like numbers with optional k/m suffix
                        star_matches = re.findall(r'\b(\d{1,3}(?:,\d{3})+|\d+\.?\d*\s*[km]?)\b', parent_text, re.IGNORECASE)
                        for match in star_matches:
                            parsed = self._parse_star_count(match)
                            if parsed and parsed > 100:  # Reasonable star count
                                info['github_stars'] = parsed
                                break
                    if info['github_stars']:
                        break
                except Exception:
                    continue
            
            # Alternative: look for specific elements that might contain star count
            if not info['github_stars']:
                possible_star_elements = driver.find_elements(By.CSS_SELECTOR, '[class*="star" i], [title*="star" i]')
                for elem in possible_star_elements:
                    try:
                        text = elem.text
                        if text:
                            parsed = self._parse_star_count(text)
                            if parsed and parsed > 100:
                                info['github_stars'] = parsed
                                break
                    except Exception:
                        continue
                        
        except Exception as e:
            print(f"    ⚠️  Error extracting detail info: {e}")
        
        return info
    
    def _format_info_summary(self, info):
        """Format extracted info for logging"""
        parts = []
        if info.get('github_url'):
            parts.append(f"GitHub: {info['github_url']}")
        if info.get('description'):
            desc = info['description'][:60] + '...' if len(info['description']) > 60 else info['description']
            parts.append(f"Desc: {desc}")
        if info.get('github_stars'):
            parts.append(f"Stars: {info['github_stars']:,}")
        if info.get('categories'):
            parts.append(f"Categories: {', '.join(info['categories'][:3])}")
        return ' | '.join(parts) if parts else 'no details found'
    
    def crawl_list_page(self, state):
        """Crawl the server list page with infinite scroll"""
        url = 'https://mcpmarket.com/server'
        
        for attempt in range(self.max_retries):
            print(f"[MCP Market] Loading list page (attempt {attempt + 1}/{self.max_retries})...")
            driver.get(url)
            print(f"[MCP Market] Waiting {self.initial_load_delay}s for initial load...")
            time.sleep(self.initial_load_delay)
            
            html = driver.page_source
            
            if self._is_403_or_blocked(driver, html):
                print(f"[MCP Market] ⚠️  403 detected! Cooling down for {self.cooldown_on_403}s...")
                time.sleep(self.cooldown_on_403)
                continue
            
            # Successfully loaded
            break
        else:
            raise RuntimeError("[MCP Market] Failed to load list page after max retries (403 blocked)")
        
        seen_urls = set()
        no_change_count = 0
        max_scrolls = 2000
        
        print(f"[MCP Market] Starting infinite scroll (max {max_scrolls} scrolls)...")
        
        for scroll in range(max_scrolls):
            html = driver.page_source
            
            # Check if blocked mid-scroll
            if self._is_403_or_blocked(driver, html):
                print(f"[MCP Market] ⚠️  403 detected during scroll {scroll}! Cooling down...")
                time.sleep(self.cooldown_on_403)
                # Try to recover by reloading current page
                driver.get(url)
                time.sleep(self.initial_load_delay)
                html = driver.page_source
            
            server_urls = re.findall(r'href="(/server/[^"]+)"', html)
            current_count = len(seen_urls)
            for u in server_urls:
                seen_urls.add(u)
            
            new_this_scroll = len(seen_urls) - current_count
            if new_this_scroll > 0:
                print(f"[MCP Market] Scroll {scroll}: +{new_this_scroll} new URLs, total={len(seen_urls)}")
            
            if len(seen_urls) == current_count:
                no_change_count += 1
                if no_change_count >= 5:  # 连续5次无变化才停止
                    print(f"[MCP Market] No new content after {no_change_count} scrolls, stopping")
                    break
            else:
                no_change_count = 0
            
            # Scroll to bottom
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            delay = self.scroll_delay + random.uniform(0, 2)
            time.sleep(delay)
        
        unique_urls = list(seen_urls)
        
        if not unique_urls:
            raise RuntimeError("[MCP Market] No server URLs found on the list page")
        
        print(f"[MCP Market] List crawling complete: {len(unique_urls)} servers found")
        
        # Extract server names from h3 elements
        headers = driver.find_elements(By.CSS_SELECTOR, 'h3')
        header_texts = [h.text.strip() for h in headers if h.text.strip()]
        
        servers = []
        for i, server_path in enumerate(unique_urls):
            slug = server_path.split('/')[-1]
            detail_url = f"https://mcpmarket.com{server_path}"
            name = header_texts[i] if i < len(header_texts) else slug.replace('-', ' ').title()
            
            servers.append({
                'name': name,
                'slug': slug,
                'detail_url': detail_url,
                'source': 'mcpmarket',
                'crawled_at': datetime.now().isoformat()
            })
        
        return servers
    
    def crawl_single_detail(self, server, state):
        """Crawl a single server detail page with retry logic"""
        slug = server['slug']
        
        for attempt in range(self.max_retries):
            try:
                driver.get(server['detail_url'])
                time.sleep(self.detail_load_delay + random.uniform(0, 3))
                
                html = driver.page_source
                
                if self._is_403_or_blocked(driver, html):
                    if attempt < self.max_retries - 1:
                        wait_time = self.cooldown_on_403 * (attempt + 1)
                        print(f"    ⚠️  403 on {slug}, waiting {wait_time}s before retry {attempt + 2}...")
                        time.sleep(wait_time)
                        continue
                    else:
                        print(f"    ❌ {slug}: 403 after {self.max_retries} retries")
                        state['failed_slugs'].append(slug)
                        return False
                
                # Extract detailed information
                info = self._extract_detail_info(driver, server)
                
                # Update server data with extracted info
                if info['github_url']:
                    server['github_url'] = info['github_url']
                if info['description']:
                    server['description'] = info['description']
                if info['github_stars']:
                    server['github_stars'] = info['github_stars']
                if info['categories']:
                    server['categories'] = info['categories']
                
                summary = self._format_info_summary(info)
                print(f"    ✅ {slug} -> {summary}")
                
                return True
                
            except Exception as e:
                if attempt < self.max_retries - 1:
                    wait_time = 30 * (attempt + 1)
                    print(f"    ⚠️  Error on {slug}: {e}, retrying in {wait_time}s...")
                    time.sleep(wait_time)
                else:
                    print(f"    ❌ {slug}: error after retries - {e}")
                    state['failed_slugs'].append(slug)
                    return False
        
        return False
    
    def crawl_details(self, driver, servers, state):
        """Crawl detail pages for all servers with progress saving"""
        total = len(servers)
        start_index = state.get('current_index', 0)
        
        # Count servers with any detail info
        processed_count = len([s for s in servers if 'github_url' in s or 'description' in s])
        
        print(f"[MCP Market] Resuming detail crawling from index {start_index}/{total}")
        print(f"[MCP Market] Already have {processed_count} servers with detail info")
        
        for i in range(start_index, total):
            server = servers[i]
            
            # Skip if already processed (has GitHub URL or description)
            if 'github_url' in server or 'description' in server:
                print(f"[MCP Market] [{i+1}/{total}] {server['slug']} - already processed, skipping")
                state['current_index'] = i + 1
                self._save_state(state)
                continue
            
            print(f"[MCP Market] [{i+1}/{total}] Processing {server['slug']}...")
            
            success = self.crawl_single_detail(driver, server, state)
            
            # Update state
            state['current_index'] = i + 1
            state['servers'] = servers
            self._save_state(state)
            
            # Save progress every 5 servers
            if (i + 1) % 5 == 0:
                progress_file = self._save_progress_json(servers, f"progress_{i+1}of{total}")
                print(f"[MCP Market] 💾 Progress saved to {progress_file.name}")
            
            # Random delay before next server (except for the last one)
            if i < total - 1 and success:
                delay = self._random_delay()
                print(f"[MCP Market] 😴 Sleeping {delay:.1f}s before next...")
        
        return servers
    
    def crawl(self):
        """Main crawl method with resume capability"""
        print("=" * 60)
        print("[MCP Market] MCP Market Crawler with Resume Capability")
        print("=" * 60)
        
        # Load previous state
        state = self._load_state()
        
        if state['phase'] == 'list':
            print(f"[MCP Market] No previous state found or starting fresh")
        else:
            print(f"[MCP Market] Resuming from phase: {state['phase']}")
            print(f"[MCP Market] Previous run started at: {state.get('started_at', 'unknown')}")
            if state.get('failed_slugs'):
                print(f"[MCP Market] Previous failed slugs: {state['failed_slugs']}")
        
        self._start_chromedriver()
        
        try:
            chrome_options = Options()
            chrome_options.add_argument('--headless')
            chrome_options.add_argument('--window-size=1920,1080')
            chrome_options.add_argument('--disable-blink-features=AutomationControlled')
            
            driver = webdriver.Remote(
                command_executor=f'http://localhost:{self.chromedriver_port}',
                options=chrome_options
            )
            
            servers = state.get('servers', [])
            
            # Phase 1: Crawl list page
            if state['phase'] == 'list':
                print("\n" + "-" * 40)
                print("PHASE 1: Crawling server list")
                print("-" * 40)
                
                servers = self.crawl_list_page(driver, state)
                state['servers'] = servers
                state['phase'] = 'details'
                state['current_index'] = 0
                self._save_state(state)
                
                # Save list results
                list_file = self._save_progress_json(servers, "list_complete")
                print(f"[MCP Market] 💾 List saved to {list_file.name}")
            
            # Phase 2: Crawl detail pages
            if state['phase'] == 'details' and servers:
                print("\n" + "-" * 40)
                print(f"PHASE 2: Crawling detail pages ({len(servers)} servers)")
                print("-" * 40)
                
                servers = self.crawl_details(driver, servers, state)
                state['servers'] = servers
                self._save_state(state)
            
            # Final save
            final_file = self._save_progress_json(servers, "final")
            
            # Clean up state file on success
            if self.state_file.exists():
                self.state_file.unlink()
                print(f"[MCP Market] 🗑️  State file cleaned up")
            
            # Summary
            with_github = len([s for s in servers if 'github_url' in s])
            with_description = len([s for s in servers if 'description' in s])
            with_stars = len([s for s in servers if 'github_stars' in s])
            with_categories = len([s for s in servers if 'categories' in s and s['categories']])
            failed = len(state.get('failed_slugs', []))
            
            print("\n" + "=" * 60)
            print("[MCP Market] CRAWLING COMPLETE")
            print("=" * 60)
            print(f"Total servers: {len(servers)}")
            print(f"With GitHub URL: {with_github}")
            print(f"With Description: {with_description}")
            print(f"With GitHub Stars: {with_stars}")
            print(f"With Categories: {with_categories}")
            print(f"Failed: {failed}")
            if failed:
                print(f"Failed slugs: {state.get('failed_slugs', [])}")
            print(f"Output file: {final_file}")
            print("=" * 60)
            
            driver.quit()
            return len(servers)
            
        except KeyboardInterrupt:
            print("\n[MCP Market] ⚠️  Interrupted by user!")
            print(f"[MCP Market] Progress saved to state file: {self.state_file}")
            print(f"[MCP Market] Run again to resume from where you left off.")
            self._save_state(state)
            raise
            
        finally:
            self._stop_chromedriver()
    
    async def run(self):
        self.crawl()


if __name__ == "__main__":
    crawler = McpmarketCrawler()
    crawler.crawl()
