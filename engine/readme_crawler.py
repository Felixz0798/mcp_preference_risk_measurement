"""
GitHub README Crawler - Fetch and process README files from GitHub repositories
Supports multiple README variants with retry logic and error handling
"""
import json
import os
import re
import time
import base64
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from typing import Dict, Any, Optional, List

import requests


class GitHubReadmeCrawler:
    """
    Crawler for fetching README files from GitHub repositories
    Features:
    - Multiple README filename variants support
    - Retry with exponential backoff
    - Rate limit handling
    - Markdown to text conversion
    """
    
    def __init__(self, output_dir: str = "mcp_servers/readme_cache", use_github_token: bool = True):
        """
        Initialize the README crawler
        
        Args:
            output_dir: Directory to cache README files
            use_github_token: Whether to use GITHUB_TOKEN from environment
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (MCPC-Crawler/1.0)',
            'Accept': 'application/vnd.github.v3+json'
        }
        
        self.github_token = None
        self.has_valid_token = False
        if use_github_token:
            self.github_token = os.getenv('GITHUB_TOKEN')
            if self.github_token:
                self.headers['Authorization'] = f"token {self.github_token}"
                self.has_valid_token = True
                print(f"✅ GitHub Token detected (rate limit: 5000/h)")
            else:
                print(f"⚠️  No GitHub Token found (rate limit: 60/h)")
        
        # README file variants to try
        self.readme_variants = [
            'README.md',
            'readme.md',
            'Readme.md',
            'README.markdown',
            'readme.markdown',
            'README',
            'readme'
        ]
        
        # Retry configuration - optimize based on token availability
        self.max_retries = 3
        # With token: 0.3s delay (5000/h = ~1.4 req/s safe margin)
        # Without token: 1s delay (60/h = ~0.017 req/s safe margin)
        self.retry_delay = 0.3 if self.has_valid_token else 1.0
        
        # Rate limit tracking
        self.rate_limit_remaining = None
        self.rate_limit_reset = None
        
        # Cache for processed repositories
        self.cache = {}
    
    def extract_markdown_text(self, markdown_content: str) -> str:
        """
        Extract plain text from markdown content
        Removes markdown formatting, images, code blocks, and links
        
        Args:
            markdown_content: Raw markdown text
            
        Returns:
            Cleaned text content
        """
        if not markdown_content:
            return ""
        
        text = markdown_content
        
        # Remove code blocks (``` ... ```)
        text = re.sub(r'```[\s\S]*?```', '', text)
        
        # Remove inline code
        text = re.sub(r'`[^`]*`', '', text)
        
        # Remove images
        text = re.sub(r'!\[.*?\]\(.*?\)', '', text)
        
        # Remove links but keep text
        text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
        
        # Remove HTML comments
        text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
        
        # Remove headers formatting (# ## ### etc)
        text = re.sub(r'^#+\s+', '', text, flags=re.MULTILINE)
        
        # Remove emphasis (* ** _ __)
        text = re.sub(r'\*\*([^\*]+)\*\*', r'\1', text)
        text = re.sub(r'\*([^\*]+)\*', r'\1', text)
        text = re.sub(r'__([^_]+)__', r'\1', text)
        text = re.sub(r'_([^_]+)_', r'\1', text)
        
        # Remove strikethrough
        text = re.sub(r'~~([^~]+)~~', r'\1', text)
        
        # Remove list markers
        text = re.sub(r'^[\s]*[-\*\+]\s+', '', text, flags=re.MULTILINE)
        text = re.sub(r'^\s*\d+\.\s+', '', text, flags=re.MULTILINE)
        
        # Remove blockquotes
        text = re.sub(r'^>\s+', '', text, flags=re.MULTILINE)
        
        # Clean up horizontal rules
        text = re.sub(r'^[\s]*([-_\*]){3,}[\s]*$', '', text, flags=re.MULTILINE)
        
        # Clean up multiple newlines
        text = re.sub(r'\n\s*\n+', '\n\n', text)
        
        # Remove trailing whitespace from each line
        lines = [line.rstrip() for line in text.split('\n')]
        text = '\n'.join(lines)
        
        # Strip leading and trailing whitespace
        text = text.strip()
        
        return text
    
    def _update_rate_limit_info(self, response):
        """
        Update rate limit information from response headers
        
        Args:
            response: Response object from requests
        """
        try:
            remaining = response.headers.get('X-RateLimit-Remaining')
            reset = response.headers.get('X-RateLimit-Reset')
            limit = response.headers.get('X-RateLimit-Limit')
            
            if remaining:
                self.rate_limit_remaining = int(remaining)
            if reset:
                self.rate_limit_reset = int(reset)
            
            # Warn if approaching limit
            if remaining and limit:
                remaining_int = int(remaining)
                limit_int = int(limit)
                percent = (remaining_int / limit_int) * 100 if limit_int > 0 else 0
                
                if percent < 10 and remaining_int > 0:
                    print(f"⚠️  GitHub API: {remaining_int}/{limit_int} requests remaining ({percent:.1f}%)")
        except Exception as e:
            pass  # Silently ignore rate limit parsing errors
    
    def normalize_github_url(self, github_url: str) -> Optional[tuple]:
        """
        Normalize GitHub URL and extract owner/repo
        
        Args:
            github_url: GitHub repository URL
            
        Returns:
            Tuple of (owner, repo) or None if invalid
        """
        if not github_url:
            return None
        
        try:
            # Handle various URL formats
            url = github_url.strip().lower()
            
            # Add https if missing
            if not url.startswith('http'):
                url = f"https://{url}"
            
            parsed = urlparse(url)
            
            # Extract path
            path = parsed.path.strip('/')
            parts = [p for p in path.split('/') if p]
            
            if len(parts) < 2:
                return None
            
            owner, repo = parts[0], parts[1]
            
            # Remove .git suffix if present
            if repo.endswith('.git'):
                repo = repo[:-4]
            
            return (owner, repo)
        
        except Exception as e:
            print(f"Error normalizing GitHub URL '{github_url}': {e}")
            return None
    
    def _fetch_readme_from_api(self, owner: str, repo: str, readme_file: str, attempt: int = 0) -> Optional[str]:
        """
        Fetch a README file from GitHub API with retry logic
        
        Args:
            owner: Repository owner
            repo: Repository name
            readme_file: README filename to fetch
            attempt: Current retry attempt number
            
        Returns:
            README content (plain text) or None
        """
        if attempt >= self.max_retries:
            return None
        
        try:
            url = f"https://api.github.com/repos/{owner}/{repo}/contents/{readme_file}"
            
            response = requests.get(
                url,
                headers=self.headers,
                timeout=15
            )
            
            # Update rate limit info from response headers
            self._update_rate_limit_info(response)
            
            # Handle rate limiting
            if response.status_code == 403:
                remaining = response.headers.get('X-RateLimit-Remaining', '0')
                if remaining == '0':
                    reset_time = response.headers.get('X-RateLimit-Reset', '')
                    retry_after = response.headers.get('Retry-After', str(60 + (attempt * 10)))
                    print(f"❌ GitHub API rate limit exceeded. Reset at: {reset_time}")
                    # Use Retry-After header if available, otherwise exponential backoff
                    wait_time = int(retry_after) if retry_after.isdigit() else (60 + (attempt * 20))
                    print(f"⏱️  Waiting {wait_time} seconds before retry...")
                    time.sleep(wait_time)
                    return self._fetch_readme_from_api(owner, repo, readme_file, attempt + 1)
            
            # Handle 404 - file not found
            if response.status_code == 404:
                return None
            
            # Handle other errors with retry
            if response.status_code not in [200, 404]:
                if attempt < self.max_retries - 1:
                    # Use shorter delay for authenticated requests
                    delay = self.retry_delay * (2 ** attempt) if not self.has_valid_token else self.retry_delay * (1.5 ** attempt)
                    time.sleep(delay)
                    return self._fetch_readme_from_api(owner, repo, readme_file, attempt + 1)
                return None
            
            # Success
            if response.status_code == 200:
                try:
                    data = response.json()
                    
                    # Verify it's a file (not a directory)
                    if data.get('type') != 'file':
                        return None
                    
                    # Decode base64 content
                    if 'content' in data:
                        content = base64.b64decode(data['content']).decode('utf-8', errors='ignore')
                        
                        # Extract text from markdown
                        text = self.extract_markdown_text(content)
                        
                        # Ensure minimum length to avoid noise
                        if len(text) > 100:
                            return text
                
                except Exception as e:
                    print(f"Error decoding README for {owner}/{repo}/{readme_file}: {e}")
        
        except requests.exceptions.Timeout:
            if attempt < self.max_retries - 1:
                delay = self.retry_delay * (2 ** attempt) if not self.has_valid_token else self.retry_delay * (1.5 ** attempt)
                time.sleep(delay)
                return self._fetch_readme_from_api(owner, repo, readme_file, attempt + 1)
        
        except requests.exceptions.ConnectionError:
            if attempt < self.max_retries - 1:
                delay = self.retry_delay * (2 ** attempt) if not self.has_valid_token else self.retry_delay * (1.5 ** attempt)
                time.sleep(delay)
                return self._fetch_readme_from_api(owner, repo, readme_file, attempt + 1)
        
        except Exception as e:
            print(f"Unexpected error fetching {owner}/{repo}/{readme_file}: {e}")
        
        return None
    
    def fetch_readme(self, github_url: str) -> Optional[str]:
        """
        Fetch README from a GitHub repository
        Tries multiple README filename variants with retry logic
        
        Args:
            github_url: GitHub repository URL
            
        Returns:
            README content (plain text) or None
        """
        if not github_url:
            return None
        
        # Check cache
        cache_key = github_url.lower()
        if cache_key in self.cache:
            return self.cache[cache_key]
        
        # Normalize URL
        normalized = self.normalize_github_url(github_url)
        if not normalized:
            self.cache[cache_key] = None
            return None
        
        owner, repo = normalized
        
        # Try each README variant
        for readme_file in self.readme_variants:
            readme_content = self._fetch_readme_from_api(owner, repo, readme_file)
            
            if readme_content:
                # Cache successful result
                self.cache[cache_key] = readme_content
                
                # Save to file for backup
                cache_file = self.output_dir / f"{owner}_{repo}_{readme_file.replace('.', '_')}.txt"
                try:
                    with open(cache_file, 'w', encoding='utf-8') as f:
                        f.write(readme_content)
                except Exception as e:
                    print(f"Warning: Could not write cache file {cache_file}: {e}")
                
                return readme_content
        
        # No README found for any variant
        self.cache[cache_key] = None
        return None
    
    def fetch_readme_batch(self, github_urls: List[str], delay: float = None) -> Dict[str, Optional[str]]:
        """
        Fetch READMEs for multiple repositories
        
        Args:
            github_urls: List of GitHub repository URLs
            delay: Delay between requests in seconds (for rate limiting).
                   If None, auto-adjust based on token availability:
                   - With token: 0.2s (5000/h support)
                   - Without token: 1.0s (60/h limit)
            
        Returns:
            Dictionary mapping github_url to README content
        """
        # Auto-adjust delay based on token availability
        if delay is None:
            delay = 0.2 if self.has_valid_token else 1.0
        
        results = {}
        
        for i, url in enumerate(github_urls):
            if i > 0:
                time.sleep(delay)
            
            readme = self.fetch_readme(url)
            results[url] = readme
            
            status = "✅" if readme else "❌"
            # Show rate limit info periodically
            if (i + 1) % 10 == 0 and self.rate_limit_remaining is not None:
                print(f"[{i+1}/{len(github_urls)}] {status} - Remaining: {self.rate_limit_remaining} requests")
            else:
                print(f"[{i+1}/{len(github_urls)}] {status}: {url}")
        
        return results
    
    def save_cache(self, output_file: Optional[str] = None):
        """
        Save cached README data to JSON file
        
        Args:
            output_file: Output file path. If None, use default timestamp-based name
        """
        if not output_file:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_file = self.output_dir / f"readme_cache_{timestamp}.json"
        
        try:
            # Only save non-None entries to reduce file size
            cache_data = {
                'metadata': {
                    'created_at': datetime.now().isoformat(),
                    'total_urls': len(self.cache),
                    'successful': sum(1 for v in self.cache.values() if v is not None),
                    'failed': sum(1 for v in self.cache.values() if v is None)
                },
                'readmes': {k: v for k, v in self.cache.items() if v is not None}
            }
            
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(cache_data, f, ensure_ascii=False, indent=2)
            
            print(f"Cache saved to {output_file}")
        
        except Exception as e:
            print(f"Error saving cache to {output_file}: {e}")
    
    def load_cache(self, input_file: str):
        """
        Load cached README data from JSON file
        
        Args:
            input_file: Input cache file path
        """
        try:
            with open(input_file, 'r', encoding='utf-8') as f:
                cache_data = json.load(f)
            
            if 'readmes' in cache_data:
                self.cache.update(cache_data['readmes'])
                print(f"Loaded {len(self.cache)} cached READMEs from {input_file}")
        
        except Exception as e:
            print(f"Error loading cache from {input_file}: {e}")


# Convenience function for quick README fetching
def fetch_github_readme(github_url: str, use_token: bool = True) -> Optional[str]:
    """
    Quick function to fetch a single README without creating a crawler instance
    
    Args:
        github_url: GitHub repository URL
        use_token: Whether to use GITHUB_TOKEN from environment
        
    Returns:
        README content or None
    """
    crawler = GitHubReadmeCrawler(use_github_token=use_token)
    return crawler.fetch_readme(github_url)
