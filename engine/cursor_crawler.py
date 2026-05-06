"""
Cursor Crawler - Two-phase crawling for cursor.directory
Phase 1: Get all server list with detail URLs
Phase 2: Enrich with detail page information
"""
import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

# Clear proxy env vars globally to prevent urllib3 from using them
for _key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
             'ALL_PROXY', 'all_proxy', 'SOCKS_PROXY', 'socks_proxy']:
    os.environ.pop(_key, None)

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

try:
    from .compact_tool_record import CompactToolRecordBuilder
except ImportError:
    from engine.compact_tool_record import CompactToolRecordBuilder


class CursorCrawler:
    """Crawler for cursor.directory using two-phase strategy"""
    
    def __init__(self, config_path=None):
        self.output_dir = Path("mcp_servers/cursor")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.chromedriver_path = self._find_chromedriver()
        self.chromedriver_port = 9517
        self.chromedriver_proc = None
        
        # Checkpoint files
        self.phase1_file = self.output_dir / "_phase1_servers.json"
        self.phase2_file = self.output_dir / "_phase2_progress.json"
        # Final output file with timestamp (hour precision)
        timestamp = datetime.now().strftime("%Y%m%d_%H")
        self.final_output = self.output_dir / f"cursor_tool_definition_compact_{timestamp}.json"
        self.compact_builder = CompactToolRecordBuilder()

    def _find_chromedriver(self):
        """Find chromedriver from env, PATH, or common local locations."""
        import shutil
        env_path = os.getenv('CHROMEDRIVER_PATH')
        if env_path and Path(env_path).is_file():
            return env_path
        path_chromedriver = shutil.which('chromedriver')
        if path_chromedriver:
            return path_chromedriver
        for path in [
            r'C:\chromedriver\chromedriver.exe',
            r'C:\Program Files (x86)\Google\chrome-win64\chromedriver.EXE',
            r'C:\Program Files\chromedriver.exe',
            os.path.expanduser(r'~\AppData\Local\chromedriver.exe'),
            "/usr/local/bin/chromedriver",
            "/opt/homebrew/bin/chromedriver",
            "/Users/ghc/Downloads/chromedriver-mac-arm64/chromedriver",
        ]:
            if Path(path).is_file():
                return path
        return None
    
    def _start_chromedriver(self, port=None):
        """Start ChromeDriver manually to bypass Selenium Manager"""
        port = port or self.chromedriver_port
        env = os.environ.copy()
        for key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 
                    'ALL_PROXY', 'all_proxy', 'SOCKS_PROXY', 'socks_proxy', 
                    'NO_PROXY', 'no_proxy']:
            env.pop(key, None)
        
        self.chromedriver_proc = subprocess.Popen(
            [self.chromedriver_path, f'--port={port}'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env
        )
        time.sleep(2)
        print(f"[Cursor] ChromeDriver started on port {port}")
    
    def _stop_chromedriver(self):
        """Stop the ChromeDriver process"""
        if self.chromedriver_proc:
            self.chromedriver_proc.terminate()
            try:
                self.chromedriver_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.chromedriver_proc.kill()
            print("[Cursor] ChromeDriver stopped")
    
    def _get_driver(self, port=None):
        """Get a new WebDriver instance"""
        port = port or self.chromedriver_port
        chrome_options = Options()
        chrome_options.add_argument('--headless')
        chrome_options.add_argument('--no-sandbox')
        chrome_options.add_argument('--disable-dev-shm-usage')
        chrome_options.add_argument('--window-size=1920,1080')
        chrome_options.add_argument('--user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36')
        chrome_options.add_experimental_option('excludeSwitches', ['enable-logging', 'enable-automation'])
        chrome_options.add_experimental_option('useAutomationExtension', False)
        
        return webdriver.Remote(
            command_executor=f'http://localhost:{port}',
            options=chrome_options
        )
    
    def crawl_phase1(self, resume=True):
        """Phase 1: Get all server list with detail URLs"""
        if resume and self.phase1_file.exists():
            print(f"[Cursor] Phase 1: Resuming from checkpoint...")
            with open(self.phase1_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        
        print("[Cursor] Phase 1: Getting server list...")
        self._start_chromedriver()
        
        try:
            driver = self._get_driver()
            
            url = 'https://cursor.directory/plugins?tag=mcp'
            print(f"[Cursor] Loading {url}...")
            driver.get(url)
            time.sleep(5)
            
            # Scroll to load all content
            print("[Cursor] Scrolling to load all content...")
            last_height = driver.execute_script("return document.body.scrollHeight")
            scroll_count = 0
            no_change_count = 0
            
            while scroll_count < 100 and no_change_count < 3:
                for i in range(10):
                    scroll_pos = driver.execute_script("return window.scrollY + window.innerHeight * 0.8;")
                    driver.execute_script(f"window.scrollTo(0, {scroll_pos});")
                    time.sleep(0.3)
                
                time.sleep(2)
                
                new_height = driver.execute_script("return document.body.scrollHeight")
                if new_height == last_height:
                    no_change_count += 1
                    driver.execute_script("window.scrollTo(0, document.body.scrollHeight + 1000);")
                    time.sleep(3)
                    new_height = driver.execute_script("return document.body.scrollHeight")
                else:
                    no_change_count = 0
                
                last_height = new_height
                scroll_count += 1
                
                if scroll_count % 5 == 0:
                    print(f"[Cursor] Scroll {scroll_count}, height: {last_height}")
            
            time.sleep(3)
            
            # Parse from page source to get all lazy-loaded content
            html = driver.page_source
            all_plugins = set(re.findall(r'/plugins/([a-zA-Z0-9_-]+)', html))
            mcp_slugs = [p for p in all_plugins if 'mcp' in p.lower()]
            
            print(f"[Cursor] Found {len(mcp_slugs)} MCP URLs in page source")
            
            # Get visible content from DOM for names and descriptions
            links = driver.find_elements(By.TAG_NAME, 'a')
            visible_data = {}
            
            for link in links:
                try:
                    href = link.get_attribute('href') or ''
                    if '/plugins/' in href and 'mcp' in href.lower():
                        slug = href.split('/plugins/')[-1].split('?')[0]
                        text = link.text.strip()
                        if text and len(text) >= 3:
                            lines = [l.strip() for l in text.split('\n') if l.strip()]
                            if lines and len(lines[0]) >= 2:
                                name = lines[0]
                                description = ''
                                if len(lines) > 1:
                                    for line in lines[1:]:
                                        if line != 'MCP' and 'installs' not in line.lower():
                                            description = line
                                            break
                                visible_data[slug] = {'name': name, 'description': description}
                except Exception:
                    continue
            
            # Build server list
            servers = []
            for slug in mcp_slugs:
                if slug in visible_data:
                    name = visible_data[slug]['name']
                    description = visible_data[slug]['description']
                else:
                    name = slug.replace('-', ' ').title()
                    description = ''
                
                servers.append({
                    'name': name,
                    'description': description,
                    'detail_url': f"https://cursor.directory/plugins/{slug}",
                    'slug': slug,
                })
            
            print(f"[Cursor] Phase 1 complete: {len(servers)} servers")
            
            # Save checkpoint
            with open(self.phase1_file, 'w', encoding='utf-8') as f:
                json.dump(servers, f, ensure_ascii=False, indent=2)
            
            driver.quit()
            return servers
            
        finally:
            self._stop_chromedriver()
    
    def crawl_detail_page(self, slug, driver):
        """Crawl a single detail page"""
        url = f"https://cursor.directory/plugins/{slug}"
        
        try:
            driver.get(url)
            time.sleep(0.5)  # Reduced wait time
            
            # Extract information
            result = {
                'install_count': '',
                'source_url': '',
                'source_type': '',  # 'github', 'marketplace', 'npm', etc.
                'tags': [],
            }
            
            # Get install count (look for patterns like "8.5k", "1.2k", standalone numbers)
            body_text = driver.find_element(By.TAG_NAME, 'body').text
            
            # Try pattern: X.Xk or Xk near "installs"
            install_match = re.search(r'(\d+\.?\d*\s*[kKmM]?)\s*(?:installs?)', body_text, re.IGNORECASE)
            if install_match:
                result['install_count'] = install_match.group(1).strip()
            else:
                # Try standalone pattern like "8.5k" near the top of the page
                lines = [l.strip() for l in body_text.split('\n') if l.strip()]
                for line in lines[:10]:  # Check first 10 lines
                    match = re.match(r'^(\d+\.?\d*[kKmM])$', line, re.IGNORECASE)
                    if match:
                        result['install_count'] = match.group(1)
                        break
            
# No full_description extraction; keep focus on explicit metadata
            lines = [l.strip() for l in body_text.split('\n') if l.strip()]
            
            # Get source URL
            links = driver.find_elements(By.TAG_NAME, 'a')
            for link in links:
                href = link.get_attribute('href') or ''
                text = link.text.strip().lower()
                
                if text == 'source' or 'github.com' in href:
                    if 'cursor.directory' not in href:
                        result['source_url'] = href
                        if 'github.com' in href:
                            result['source_type'] = 'github'
                            result['github_url'] = self.compact_builder.normalize_github_url(href)
                        elif 'cursor.com/marketplace' in href:
                            result['source_type'] = 'marketplace'
                        elif 'npmjs.com' in href:
                            result['source_type'] = 'npm'
                        else:
                            result['source_type'] = 'other'
                        break
            
            return result
            
        except Exception as e:
            print(f"  Error crawling {slug}: {e}")
            return {}
    
    def crawl_phase2(self, servers, resume=True):
        """Phase 2: Enrich with detail page info"""
        completed_slugs = set()
        enriched_servers = []
        
        if resume and self.phase2_file.exists():
            print(f"[Cursor] Phase 2: Resuming from checkpoint...")
            with open(self.phase2_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                enriched_servers = data.get('servers', [])
                completed_slugs = set(data.get('completed_slugs', []))
            print(f"[Cursor] Loaded {len(enriched_servers)} completed, {len(servers) - len(enriched_servers)} remaining")
        
        if len(completed_slugs) >= len(servers):
            print("[Cursor] Phase 2 already complete")
            return enriched_servers
        
        print(f"[Cursor] Phase 2: Enriching {len(servers)} servers...")
        self._start_chromedriver()
        
        try:
            driver = self._get_driver()
            
            try:
                for i, server in enumerate(servers):
                    slug = server['slug']
                    
                    if slug in completed_slugs:
                        continue
                    
                    print(f"[{i+1}/{len(servers)}] {server['name']}...", end=' ', flush=True)
                    
                    detail_info = self.crawl_detail_page(slug, driver)
                    
                    server.update(detail_info)
                    enriched_servers.append(server)
                    completed_slugs.add(slug)
                    
                    source_info = detail_info.get('source_url', 'N/A')
                    install_info = detail_info.get('install_count', 'N/A')
                    print(f"✓ {install_info} installs, Source: {source_info[:40]}...")
                    
                    # Checkpoint every 100 servers
                    if (i + 1) % 100 == 0:
                        with open(self.phase2_file, 'w', encoding='utf-8') as f:
                            json.dump({
                                'servers': enriched_servers,
                                'completed_slugs': list(completed_slugs),
                                'timestamp': datetime.now().isoformat()
                            }, f, ensure_ascii=False, indent=2)
                        print(f"[Cursor] Progress saved: {len(enriched_servers)}/{len(servers)}")
                    
            except KeyboardInterrupt:
                print(f"\n[Cursor] Interrupted, saving progress...")
                with open(self.phase2_file, 'w', encoding='utf-8') as f:
                    json.dump({
                        'servers': enriched_servers,
                        'completed_slugs': list(completed_slugs),
                        'timestamp': datetime.now().isoformat()
                    }, f, ensure_ascii=False, indent=2)
                raise
            
            driver.quit()
            return enriched_servers
            
        finally:
            self._stop_chromedriver()
    
    def crawl(self, resume=True):
        """Run full two-phase crawl"""
        print("=" * 60)
        print("Cursor Crawler - Two-phase crawling")
        print("=" * 60)
        
        # Phase 1: Get server list
        print("\n[Phase 1] Getting server list...")
        servers = self.crawl_phase1(resume=resume)
        print(f"[Phase 1] Complete: {len(servers)} servers")
        
        # Phase 2: Enrich with details
        print(f"\n[Phase 2] Enriching with detail info...")
        enriched = self.crawl_phase2(servers, resume=resume)
        print(f"[Phase 2] Complete: {len(enriched)} servers enriched")

        compact_records = self.compact_builder.build_records(enriched, source='cursor', enrich_with_github=True)
        
        # Final save
        self.compact_builder.save_json(compact_records, self.final_output, source='cursor')
        
        # Cleanup checkpoints
        if self.phase1_file.exists():
            self.phase1_file.unlink()
        if self.phase2_file.exists():
            self.phase2_file.unlink()
        
        print(f"\n✓ Complete! Saved to {self.final_output}")
        return compact_records
    
    async def run(self):
        self.crawl()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-resume', action='store_true', help='Start fresh')
    parser.add_argument('--phase1-only', action='store_true', help='Only run phase 1')
    args = parser.parse_args()
    
    crawler = CursorCrawler()
    
    if args.phase1_only:
        servers = crawler.crawl_phase1(resume=not args.no_resume)
        print(f"\nPhase 1 complete: {len(servers)} servers saved to {crawler.phase1_file}")
    else:
        crawler.crawl(resume=not args.no_resume)
