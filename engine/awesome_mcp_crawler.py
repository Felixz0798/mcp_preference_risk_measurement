"""
Awesome MCP Crawler - Two-phase crawling with incremental persistence
Phase 1: Crawl list pages (name, author, detail_url, description)
Phase 2: Crawl detail pages (github_url, README, model-visible tool definitions)
"""
import json
import os
import re
import time
import base64
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .readme_crawler import GitHubReadmeCrawler

proxies = None


class AwesomeMcpCrawler:
    """Crawler for mcpservers.org with two-phase crawling"""
    
    def __init__(self, config_path=None):
        self.output_dir = Path("mcp_servers/awesome")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
        }
        self.github_token = os.getenv('GITHUB_TOKEN')
        
        # Initialize README crawler
        self.readme_crawler = GitHubReadmeCrawler(
            output_dir=str(self.output_dir / "readme_cache"),
            use_github_token=True
        )
        
        # Intermediate files
        self.phase1_file = self.output_dir / "_phase1_servers.json"
        self.phase2_file = self.output_dir / "_phase2_progress.json"
        # Final output file with timestamp (hour precision)
        timestamp = datetime.now().strftime("%Y%m%d_%H")
        self.final_file = self.output_dir / f"awesome_{timestamp}.json"
        self.repo_file_cache = {}
        self.github_rate_limit = {}
    
    def extract_markdown_text(self, markdown_content: str) -> str:
        """
        Extract plain text from markdown, removing images and formatting
        Delegates to the GitHubReadmeCrawler's method for consistency
        """
        return self.readme_crawler.extract_markdown_text(markdown_content)
    def fetch_github_readme(self, github_url: str) -> str:
        """
        Fetch README content from GitHub repository
        Uses GitHubReadmeCrawler for efficient retrieval with retry logic
        """
        if not github_url:
            return ""
        
        try:
            readme_content = self.readme_crawler.fetch_readme(github_url)
            return readme_content if readme_content else ""
        except Exception as e:
            print(f"Error fetching README for {github_url}: {e}")
            return ""

    def _github_headers(self, accept: str = 'application/vnd.github.v3+json') -> dict:
        headers = {
            'Accept': accept,
            'User-Agent': 'MCPC-Crawler/1.0'
        }
        if self.github_token:
            headers['Authorization'] = f"token {self.github_token}"
        return headers

    def _request_with_retries(self, url: str, headers: dict = None, timeout: int = 15, max_retries: int = 3, label: str = 'request'):
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                response = requests.get(
                    url,
                    headers=headers or self.headers,
                    proxies=proxies,
                    timeout=timeout
                )
                if response.status_code in {408, 425, 429, 500, 502, 503, 504} and attempt < max_retries:
                    delay = min(2 ** attempt, 20)
                    retry_after = response.headers.get('Retry-After')
                    if retry_after and retry_after.isdigit():
                        delay = min(int(retry_after), 60)
                    print(f"  [{label} retry {attempt + 1}/{max_retries}: HTTP {response.status_code}, wait={delay}s]", end='', flush=True)
                    time.sleep(delay)
                    continue
                return response
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= max_retries:
                    break
                delay = min(2 ** attempt, 20)
                print(f"  [{label} retry {attempt + 1}/{max_retries}: {exc.__class__.__name__}, wait={delay}s]", end='', flush=True)
                time.sleep(delay)

        if last_error:
            print(f"  [{label} failed: {last_error.__class__.__name__}]", end='', flush=True)
        return None

    def _update_github_rate_limit(self, response):
        if not response:
            return
        remaining = response.headers.get('X-RateLimit-Remaining')
        limit = response.headers.get('X-RateLimit-Limit')
        reset = response.headers.get('X-RateLimit-Reset')
        resource = response.headers.get('X-RateLimit-Resource')
        if remaining is not None:
            self.github_rate_limit = {
                'remaining': remaining,
                'limit': limit,
                'reset': reset,
                'resource': resource
            }

    def _github_rate_limit_message(self, response) -> str:
        remaining = response.headers.get('X-RateLimit-Remaining', 'unknown')
        limit = response.headers.get('X-RateLimit-Limit', 'unknown')
        reset = response.headers.get('X-RateLimit-Reset', '')
        resource = response.headers.get('X-RateLimit-Resource', 'unknown')
        reset_in = ''
        if reset and reset.isdigit():
            reset_in = f", reset_in={max(0, int(reset) - int(time.time()))}s"
        return f"remaining={remaining}/{limit}, resource={resource}{reset_in}"

    def _github_get_json(self, api_url: str, timeout: int = 15, accept: str = 'application/vnd.github.v3+json', max_retries: int = 3):
        headers = self._github_headers(accept=accept)
        for attempt in range(max_retries + 1):
            response = self._request_with_retries(
                api_url,
                headers=headers,
                timeout=timeout,
                max_retries=0,
                label='GitHub'
            )
            self._update_github_rate_limit(response)
            if response is None:
                if attempt < max_retries:
                    time.sleep(min(2 ** attempt, 20))
                    continue
                return None

            if response.status_code == 200:
                try:
                    return response.json()
                except Exception:
                    return None

            if response.status_code == 404:
                return None

            if response.status_code in {403, 429}:
                msg = self._github_rate_limit_message(response)
                body = response.text[:180].replace('\n', ' ')
                print(f"  [GitHub limited: {msg}; {body}]", end='', flush=True)
                reset = response.headers.get('X-RateLimit-Reset')
                wait_seconds = 0
                if reset and reset.isdigit():
                    wait_seconds = max(0, int(reset) - int(time.time())) + 2
                if attempt < max_retries and wait_seconds <= 60:
                    time.sleep(wait_seconds or min(2 ** attempt, 20))
                    continue
                return None

            if response.status_code in {408, 425, 500, 502, 503, 504} and attempt < max_retries:
                delay = min(2 ** attempt, 20)
                print(f"  [GitHub retry {attempt + 1}/{max_retries}: HTTP {response.status_code}, wait={delay}s]", end='', flush=True)
                time.sleep(delay)
                continue

            print(f"  [GitHub HTTP {response.status_code}]", end='', flush=True)
            return None

        return None

    def get_github_rate_limit_status(self) -> dict:
        data = self._github_get_json("https://api.github.com/rate_limit", timeout=15, max_retries=1)
        if not isinstance(data, dict):
            return self.github_rate_limit or {}
        core = data.get('resources', {}).get('core', {})
        search = data.get('resources', {}).get('search', {})
        return {
            'core': core,
            'search': search,
            'last_headers': self.github_rate_limit
        }

    def _fetch_repo_metadata(self, github_url: str) -> dict:
        owner, repo = self.parse_github_repo(github_url)
        if not owner or not repo:
            return {}

        data = self._github_get_json(f"https://api.github.com/repos/{owner}/{repo}")
        if not isinstance(data, dict):
            return {}

        return {
            'full_name': data.get('full_name', ''),
            'description': data.get('description') or '',
            'html_url': data.get('html_url') or github_url,
            'homepage': data.get('homepage') or '',
            'language': data.get('language') or '',
            'topics': data.get('topics') or [],
            'stars': data.get('stargazers_count'),
            'forks': data.get('forks_count'),
            'open_issues': data.get('open_issues_count'),
            'default_branch': data.get('default_branch') or 'main',
            'created_at': data.get('created_at') or '',
            'updated_at': data.get('updated_at') or '',
            'pushed_at': data.get('pushed_at') or '',
            'archived': data.get('archived'),
            'disabled': data.get('disabled'),
            'license': (data.get('license') or {}).get('spdx_id') if isinstance(data.get('license'), dict) else None
        }

    def _fetch_github_file_text(self, github_url: str, path: str, ref: str = None) -> str:
        owner, repo = self.parse_github_repo(github_url)
        if not owner or not repo or not path:
            return ""

        cache_key = (owner.lower(), repo.lower(), path, ref or '')
        if cache_key in self.repo_file_cache:
            return self.repo_file_cache[cache_key]

        api_url = f"https://api.github.com/repos/{owner}/{repo}/contents/{path}"
        if ref:
            api_url += f"?ref={ref}"

        data = self._github_get_json(api_url)
        text = ""
        try:
            if isinstance(data, dict) and data.get('type') == 'file':
                if data.get('encoding') == 'base64' and data.get('content'):
                    text = base64.b64decode(data['content']).decode('utf-8', errors='ignore')
                elif data.get('download_url'):
                    raw_resp = self._request_with_retries(
                        data['download_url'],
                        headers=self._github_headers(accept='text/plain'),
                        timeout=20,
                        max_retries=3,
                        label='GitHub raw'
                    )
                    if raw_resp is not None and raw_resp.status_code == 200:
                        text = raw_resp.text
        except Exception:
            text = ""

        self.repo_file_cache[cache_key] = text
        return text

    def _fetch_readme_bundle(self, github_url: str, default_branch: str = None) -> dict:
        variants = [
            'README.md', 'readme.md', 'Readme.md',
            'README.markdown', 'readme.markdown', 'README', 'readme'
        ]
        for path in variants:
            raw = self._fetch_github_file_text(github_url, path, ref=default_branch)
            if raw:
                return {
                    'path': path,
                    'raw_markdown': raw,
                    'plain_text': self.extract_markdown_text(raw),
                    'code_blocks': self._extract_markdown_code_blocks(raw)
                }

        plain_text = self.fetch_github_readme(github_url)
        return {
            'path': '',
            'raw_markdown': '',
            'plain_text': plain_text,
            'code_blocks': []
        }

    def _extract_markdown_code_blocks(self, markdown_content: str) -> list:
        blocks = []
        if not markdown_content:
            return blocks

        for match in re.finditer(r'(```|~~~)([^\n`]*)\n([\s\S]*?)\1', markdown_content):
            language = match.group(2).strip()
            content = match.group(3).strip()
            if not content:
                continue
            blocks.append({
                'language': language,
                'content': content[:30000]
            })
        return blocks[:60]

    def _fetch_repo_tree(self, github_url: str, default_branch: str = None) -> list:
        owner, repo = self.parse_github_repo(github_url)
        if not owner or not repo:
            return []

        branch = default_branch or 'HEAD'
        api_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
        data = self._github_get_json(api_url, timeout=25)
        if not isinstance(data, dict):
            return []

        return [
            item for item in data.get('tree', [])
            if isinstance(item, dict) and item.get('type') == 'blob' and item.get('path')
        ]

    def _is_behavior_candidate_file(self, path: str) -> bool:
        lowered = path.lower()
        filename = lowered.rsplit('/', 1)[-1]
        if any(part in lowered for part in ['/node_modules/', '/dist/', '/build/', '/vendor/', '/.git/']):
            return False
        if lowered.startswith(('node_modules/', 'coverage/', '.git/')):
            return False
        if any(token in lowered for token in ['.test.', '.spec.', '/test/', '/tests/', '/spec/', '/fixtures/', '__tests__']):
            return False
        if lowered.startswith(('test/', 'tests/', 'spec/', 'fixtures/')):
            return False
        if filename in {
            'package.json', 'mcp.json', 'server.json', 'smithery.yaml', 'smithery.yml',
            'claude_desktop_config.json', 'pyproject.toml', 'index.ts', 'index.js',
            'main.ts', 'main.js', 'main.go', 'app.ts', 'app.js', 'cli.ts', 'cli.js'
        }:
            return True
        if lowered.startswith(('src/', 'operations/', 'cmd/', 'internal/', 'pkg/', 'examples/')) and lowered.endswith(('.go', '.lisp', '.ros', '.bsl', '.ps1')):
            return True
        if any(token in lowered for token in ['mcp', 'server', 'tool', 'tools', 'prompt', 'resource']):
            return lowered.endswith((
                '.py', '.ts', '.tsx', '.js', '.jsx', '.go', '.lisp', '.ros', '.bsl', '.ps1',
                '.json', '.yaml', '.yml', '.toml', '.md'
            ))
        return False

    def _select_behavior_files(self, tree: list, limit: int = 35) -> list:
        candidates = [item['path'] for item in tree if self._is_behavior_candidate_file(item['path'])]
        priority_terms = [
            'mcp.json', 'server.json', 'package.json', 'smithery',
            'index.', 'main.', 'server.', 'tools.', 'tool.', 'prompts.', 'resources.'
        ]

        def score(path):
            lowered = path.lower()
            score_value = 0
            for idx, term in enumerate(priority_terms):
                if term in lowered:
                    score_value += 100 - idx
            if lowered.startswith('src/'):
                score_value += 25
            if lowered.startswith(('build/', 'dist/', 'lib/')):
                score_value -= 40
            score_value -= lowered.count('/') * 4
            return score_value

        return sorted(set(candidates), key=score, reverse=True)[:limit]

    def _extract_json_behavior(self, obj, source_path: str, surface: dict, context_key: str = ''):
        if isinstance(obj, dict):
            name = obj.get('name')
            description = obj.get('description') or obj.get('desc')
            input_schema = obj.get('inputSchema') or obj.get('input_schema') or obj.get('schema') or obj.get('parameters')
            kind = obj.get('type') or obj.get('kind') or ''
            if name and input_schema and 'prompt' not in str(kind).lower() and 'resource' not in str(kind).lower():
                surface['tools'].append({
                    'name': name,
                    'description': description or '',
                    'input_schema': input_schema,
                    'source': source_path,
                    'extraction_method': 'json_object',
                    'definition_confidence': 'medium' if str(source_path).lower().endswith('.md') else 'high',
                    'line_start': None,
                    'line_end': None
                })

            for key in ('tools',):
                value = obj.get(key)
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            item_copy = dict(item)
                            item_copy.setdefault('source', source_path)
                            item_copy.setdefault('extraction_method', f'json_{key}_array')
                            item_copy.setdefault('definition_confidence', 'medium' if str(source_path).lower().endswith('.md') else 'high')
                            item_copy.setdefault('line_start', None)
                            item_copy.setdefault('line_end', None)
                            surface['tools'].append(item_copy)

            for key, value in obj.items():
                self._extract_json_behavior(value, source_path, surface, context_key=key)
        elif isinstance(obj, list):
            for item in obj:
                self._extract_json_behavior(item, source_path, surface, context_key=context_key)

    def _parse_json_like_behavior(self, text: str, source_path: str, surface: dict):
        try:
            obj = json.loads(text)
            self._extract_json_behavior(obj, source_path, surface)
        except Exception:
            return

    def _extract_dynamic_tool_provider_from_source(self, text: str, source_path: str, surface: dict):
        if not text or 'ListToolsRequestSchema' not in text:
            return
        if not re.search(r'\b(listTools|tool/list|tools/list)\b', text):
            return

        base_url = self._extract_named_string(text, ['baseUrl'])
        list_endpoint = ''
        endpoint_match = re.search(r'new\s+URL\(\s*`([^`]*?/tool/list[^`]*)`', text)
        if endpoint_match:
            list_endpoint = endpoint_match.group(1)
        else:
            endpoint_match = re.search(r'["\']([^"\']*?/tool/list[^"\']*)["\']', text)
            if endpoint_match:
                list_endpoint = endpoint_match.group(1)

        if list_endpoint.startswith('${this.baseUrl}') and base_url:
            list_endpoint = list_endpoint.replace('${this.baseUrl}', base_url)
        elif list_endpoint.startswith('/') and base_url:
            list_endpoint = base_url.rstrip('/') + list_endpoint

        pack_id = ''
        pack_match = re.search(r'url\.searchParams\.append\(\s*["\']packId["\']\s*,\s*["\']([^"\']+)["\']', text)
        if pack_match:
            pack_id = pack_match.group(1)

        handler_index = text.find('setRequestHandler(ListToolsRequestSchema')
        if handler_index == -1:
            handler_index = text.find('ListToolsRequestSchema')

        surface['dynamic_tool_providers'].append({
            'source': source_path,
            'extraction_method': 'dynamic_list_tools_request_handler',
            'list_endpoint': list_endpoint,
            'pack_id': pack_id,
            'requires_auth': bool(re.search(r'Authorization|api[_-]?key|API_KEY|Bearer', text, flags=re.IGNORECASE)),
            'line_start': self._line_number(text, handler_index) if handler_index != -1 else None,
            'line_end': self._line_number(text, handler_index) if handler_index != -1 else None
        })

    def _extract_readme_tool_list(self, readme_bundle: dict, surface: dict):
        raw = readme_bundle.get('raw_markdown') or ''
        if not raw:
            return

        heading_match = re.search(
            r'^\s{0,3}#{1,4}\s*(?:[^\n#]*\bTool(?:s)?\b[^\n#]*|[^\n#]*\u5de5\u5177[^\n#]*|[^\n#]*\u0438\u043d\u0441\u0442\u0440\u0443\u043c\u0435\u043d\u0442[^\n#]*)\s*:?\s*$',
            raw,
            flags=re.IGNORECASE | re.MULTILINE
        )
        if not heading_match:
            return

        next_heading = re.search(r'^\s{0,3}#{1,3}\s+\S+', raw[heading_match.end():], flags=re.MULTILINE)
        section_end = heading_match.end() + next_heading.start() if next_heading else min(len(raw), heading_match.end() + 6000)
        section = raw[heading_match.end():section_end]
        source = f"{readme_bundle.get('path') or 'README'}#tool-list"

        for match in re.finditer(r'^\s*[-*][ \t]+\[([^\]]{2,180})\]\(([^)]+)\)(?:[ \t]*[-:：][ \t]*(.{1,400}))?', section, flags=re.MULTILINE):
            title = self._decode_js_string_content(match.group(1)).strip()
            url = match.group(2).strip()
            trailing_desc = (match.group(3) or '').strip()
            name = re.sub(r'\s+', '_', title.strip().lower())
            name = re.sub(r'[^a-z0-9_\-\u4e00-\u9fff]+', '_', name).strip('_-') or title
            surface['tools'].append({
                'name': name,
                'description': trailing_desc or title,
                'input_schema': '',
                'source': source,
                'extraction_method': 'readme_tool_list',
                'definition_confidence': 'low',
                'documentation_url': url,
                'line_start': self._line_number(raw, heading_match.end() + match.start()),
                'line_end': self._line_number(raw, heading_match.end() + match.end()),
                'raw_snippet': self._short_snippet(match.group(0), 0, len(match.group(0)), limit=1000)
            })

        item_pattern = (
            r'^\s*(?:[-*]|\d+\.)[ \t]+'
            r'(?:\*\*)?`?([A-Za-z0-9_.:\-/]{2,180})`?(?:\*\*)?'
            r'(?:[ \t]*[-:：]\s*(.{1,700}))?$'
        )
        for match in re.finditer(item_pattern, section, flags=re.MULTILINE):
            name = match.group(1).strip().strip('`')
            description = (match.group(2) or '').strip()
            if not description and not re.search(r'[_\-/]', name):
                continue
            if name.lower() in {'tool', 'tools', 'api', 'mcp'}:
                continue
            surface['tools'].append({
                'name': name,
                'description': description or name,
                'input_schema': '',
                'source': source,
                'extraction_method': 'readme_tool_section_item',
                'definition_confidence': 'low',
                'line_start': self._line_number(raw, heading_match.end() + match.start()),
                'line_end': self._line_number(raw, heading_match.end() + match.end()),
                'raw_snippet': self._short_snippet(match.group(0), 0, len(match.group(0)), limit=1000)
            })

    def _short_snippet(self, text: str, start: int, end: int, limit: int = 2200) -> str:
        snippet = text[max(0, start):min(len(text), end)]
        snippet = re.sub(r'\s+', ' ', snippet).strip()
        return snippet[:limit]

    def _find_matching_delimiter(self, text: str, open_index: int, open_char: str, close_char: str) -> int:
        depth = 0
        quote = ''
        escaped = False
        for idx in range(open_index, len(text)):
            char = text[idx]
            if quote:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == quote:
                    quote = ''
                continue
            if char in {'"', "'", '`'}:
                quote = char
                continue
            if char == open_char:
                depth += 1
            elif char == close_char:
                depth -= 1
                if depth == 0:
                    return idx
        return -1

    def _split_top_level_args(self, text: str) -> list:
        args = []
        start = 0
        stack = []
        quote = ''
        escaped = False
        pairs = {'(': ')', '{': '}', '[': ']'}
        closing = {')', '}', ']'}
        for idx, char in enumerate(text):
            if quote:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == quote:
                    quote = ''
                continue
            if char in {'"', "'", '`'}:
                quote = char
                continue
            if char in pairs:
                stack.append(pairs[char])
            elif char in closing and stack and char == stack[-1]:
                stack.pop()
            elif char == ',' and not stack:
                args.append(text[start:idx].strip())
                start = idx + 1
        tail = text[start:].strip()
        if tail:
            args.append(tail)
        return args

    def _decode_js_string_content(self, content: str) -> str:
        if not content:
            return ''
        replacements = {
            r'\\': '\\',
            r'\"': '"',
            r"\'": "'",
            r'\`': '`',
            r'\n': '\n',
            r'\r': '\r',
            r'\t': '\t'
        }
        decoded = content
        for source, target in replacements.items():
            decoded = decoded.replace(source, target)

        def decode_unicode(match):
            try:
                return chr(int(match.group(1), 16))
            except Exception:
                return match.group(0)

        decoded = re.sub(r'\\u\{([0-9a-fA-F]+)\}', decode_unicode, decoded)
        decoded = re.sub(r'\\u([0-9a-fA-F]{4})', decode_unicode, decoded)
        return decoded

    def _parse_string_literal_at(self, text: str, quote_index: int):
        if not text or quote_index < 0 or quote_index >= len(text):
            return None
        quote = text[quote_index]
        if quote not in {'"', "'", '`'}:
            return None

        chars = []
        escaped = False
        for idx in range(quote_index + 1, len(text)):
            char = text[idx]
            if escaped:
                chars.append('\\' + char)
                escaped = False
                continue
            if char == '\\':
                escaped = True
                continue
            if char == quote:
                return self._decode_js_string_content(''.join(chars)).strip(), idx + 1
            chars.append(char)
        return None

    def _find_first_string_literal(self, text: str) -> str:
        if not text:
            return ''
        for idx, char in enumerate(text):
            if char not in {'"', "'", '`'}:
                continue
            parsed = self._parse_string_literal_at(text, idx)
            if parsed:
                return parsed[0]
        return ''

    def _extract_first_string(self, text: str) -> str:
        return self._find_first_string_literal(text)

    def _extract_named_string(self, text: str, field_names: list) -> str:
        fields = '|'.join(re.escape(name) for name in field_names)
        pattern = rf'\b(?:{fields})\b\s*[:=]\s*'
        match = re.search(pattern, text or '')
        if not match:
            return ''

        idx = match.end()
        while idx < len(text) and text[idx].isspace():
            idx += 1
        if idx < len(text) and text[idx] == '(':
            end = self._find_matching_delimiter(text, idx, '(', ')')
            if end != -1:
                parts = []
                search_from = idx + 1
                while search_from < end:
                    parsed = None
                    for literal_index in range(search_from, end):
                        if text[literal_index] in {'"', "'", '`'}:
                            parsed = self._parse_string_literal_at(text, literal_index)
                            break
                    if not parsed:
                        break
                    parts.append(parsed[0])
                    search_from = parsed[1]
                if parts:
                    return re.sub(r'\s+', ' ', ' '.join(part.strip() for part in parts if part.strip())).strip()
        parsed = self._parse_string_literal_at(text, idx)
        return parsed[0] if parsed else ''

    def _extract_schema_like_field(self, text: str) -> str:
        if not text:
            return ''

        match = re.search(r'(?:inputSchema|input_schema|schema|parameters)\s*[:=]\s*', text)
        if not match:
            return ''

        start = match.end()
        while start < len(text) and text[start].isspace():
            start += 1
        if start >= len(text):
            return ''

        opener = text[start]
        pairs = {'{': '}', '[': ']', '(': ')'}
        if opener in pairs:
            end = self._find_matching_delimiter(text, start, opener, pairs[opener])
            if end != -1:
                return self._short_snippet(text, start, end + 1, limit=12000)

        line_end = text.find('\n', start)
        if line_end == -1:
            line_end = min(len(text), start + 12000)
        return self._short_snippet(text, start, line_end, limit=12000)

    def _line_number(self, text: str, index: int) -> int:
        return text.count('\n', 0, max(0, index)) + 1

    def _append_tool_evidence(self, surface: dict, name: str, description: str, schema_hint, source_path: str, method: str, raw_snippet: str, line_start: int = None, line_end: int = None, definition_confidence: str = None):
        if not name:
            return

        surface['tools'].append({
            'name': name,
            'description': description or '',
            'input_schema': schema_hint or '',
            'source': source_path,
            'extraction_method': method,
            'definition_confidence': definition_confidence or ('medium' if str(source_path).lower().endswith('.md') else 'high'),
            'line_start': line_start,
            'line_end': line_end,
            'raw_snippet': self._short_snippet(raw_snippet, 0, len(raw_snippet), limit=12000)
        })

    def _iter_object_literals_containing(self, text: str, field_pattern: str):
        for match in re.finditer(field_pattern, text):
            open_index = text.rfind('{', 0, match.start())
            if open_index == -1:
                continue
            close_index = self._find_matching_delimiter(text, open_index, '{', '}')
            if close_index == -1 or close_index < match.end():
                continue
            yield open_index, close_index + 1, text[open_index:close_index + 1]

    def _extract_tool_objects_from_source(self, text: str, source_path: str, surface: dict):
        field_pattern = r'\bname\s*[:=]\s*["\'`][^"\'`]{1,240}["\'`]'
        for start, end, obj_text in self._iter_object_literals_containing(text, field_pattern):
            if not re.search(r'\b(description|inputSchema|input_schema|schema|parameters)\b', obj_text):
                continue
            if not re.search(r'\b(inputSchema|input_schema|schema|parameters)\b', obj_text):
                parent = text[max(0, start - 80):start].lower()
                if 'tools' not in parent and 'tool' not in parent:
                    continue

            name = self._extract_named_string(obj_text, ['name'])
            description = self._extract_named_string(obj_text, ['description', 'desc'])
            schema_hint = self._extract_schema_like_field(obj_text)
            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                'balanced_tool_object',
                obj_text,
                self._line_number(text, start),
                self._line_number(text, end)
            )

    def _extract_tool_calls_from_source(self, text: str, source_path: str, surface: dict):
        call_pattern = r'(?:\b(?:server|mcp|fastMcp|app)\s*|this\.server\s*)\.\s*(tool|registerTool|addTool)\s*\('
        for match in re.finditer(call_pattern, text):
            if match.start() > 0 and text[match.start() - 1] == '@':
                continue
            open_index = text.find('(', match.start())
            close_index = self._find_matching_delimiter(text, open_index, '(', ')')
            if close_index == -1:
                continue

            call_text = text[match.start():close_index + 1]
            args_text = text[open_index + 1:close_index]
            args = self._split_top_level_args(args_text)
            name = ''
            description = ''
            schema_hint = ''

            if args:
                if args[0].lstrip().startswith('{'):
                    name = self._extract_named_string(args[0], ['name'])
                    description = self._extract_named_string(args[0], ['description', 'desc'])
                    schema_hint = self._extract_schema_like_field(args[0])
                else:
                    name = self._extract_first_string(args[0])
                    if len(args) > 1:
                        if args[1].lstrip().startswith('{'):
                            description = self._extract_named_string(args[1], ['description', 'desc'])
                            schema_hint = self._extract_schema_like_field(args[1])
                        else:
                            description = self._extract_first_string(args[1])
                    if len(args) > 2 and not schema_hint:
                        schema_hint = self._extract_schema_like_field(args[2])
                        if not schema_hint and args[2].lstrip().startswith(('{', 'z.')):
                            schema_hint = self._short_snippet(args[2], 0, len(args[2]), limit=1600)

            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                f'balanced_{match.group(1)}_call',
                call_text,
                self._line_number(text, match.start()),
                self._line_number(text, close_index)
            )

    def _extract_ts_const_strings(self, text: str) -> dict:
        constants = {}
        for match in re.finditer(r'\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*', text or ''):
            idx = match.end()
            while idx < len(text) and text[idx].isspace():
                idx += 1
            parsed = self._parse_string_literal_at(text, idx)
            if parsed:
                constants[match.group(1)] = parsed[0]
        return constants

    def _resolve_ts_string_expression(self, expression: str, constants: dict) -> str:
        expression = (expression or '').strip()
        if not expression:
            return ''
        parsed = self._parse_string_literal_at(expression, 0)
        if parsed:
            return parsed[0]
        if expression in constants:
            return constants[expression]
        return ''

    def _extract_class_property_expression(self, class_body: str, property_name: str) -> str:
        match = re.search(rf'\b{re.escape(property_name)}\s*=\s*', class_body)
        if not match:
            return ''
        start = match.end()
        idx = start
        stack = []
        quote = ''
        escaped = False
        pairs = {'(': ')', '{': '}', '[': ']'}
        closing = {')', '}', ']'}
        while idx < len(class_body):
            char = class_body[idx]
            if quote:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == quote:
                    quote = ''
                idx += 1
                continue
            if char in {'"', "'", '`'}:
                quote = char
                idx += 1
                continue
            if char in pairs:
                stack.append(pairs[char])
            elif char in closing and stack and char == stack[-1]:
                stack.pop()
            elif char == ';' and not stack:
                return class_body[start:idx].strip()
            idx += 1
        return class_body[start:idx].strip()

    def _extract_base_tool_classes_from_source(self, text: str, source_path: str, surface: dict):
        if not text or 'extends BaseTool' not in text:
            return
        constants = self._extract_ts_const_strings(text)
        for match in re.finditer(r'\bexport\s+class\s+([A-Za-z_$][\w$]*)\s+extends\s+BaseTool\b|\bclass\s+([A-Za-z_$][\w$]*)\s+extends\s+BaseTool\b', text):
            open_index = text.find('{', match.end())
            if open_index == -1:
                continue
            close_index = self._find_matching_delimiter(text, open_index, '{', '}')
            if close_index == -1:
                next_class = re.search(r'\b(?:export\s+)?class\s+[A-Za-z_$][\w$]*\s+extends\s+BaseTool\b', text[open_index + 1:])
                close_index = open_index + 1 + next_class.start() if next_class else len(text) - 1
            class_body = text[open_index + 1:close_index]
            name_expr = self._extract_class_property_expression(class_body, 'name')
            description_expr = self._extract_class_property_expression(class_body, 'description')
            schema_expr = self._extract_class_property_expression(class_body, 'schema')
            name = self._resolve_ts_string_expression(name_expr, constants)
            description = self._resolve_ts_string_expression(description_expr, constants)
            schema_hint = ''
            if schema_expr:
                schema_hint = self._short_snippet(schema_expr, 0, len(schema_expr), limit=12000)

            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                'typescript_base_tool_class',
                text[match.start():close_index + 1],
                self._line_number(text, match.start()),
                self._line_number(text, close_index)
            )

    def _extract_go_const_strings(self, text: str) -> dict:
        constants = {}
        for match in re.finditer(r'^\s*(?:const\s+)?([A-Za-z_][\w]*)\s*(?:[A-Za-z_][\w\.\*\[\]]*\s*)?=\s*', text or '', flags=re.MULTILINE):
            parsed = self._parse_string_literal_at(text, match.end())
            if parsed:
                constants[match.group(1)] = parsed[0]
        return constants

    def _resolve_go_string_expression(self, expression: str, constants: dict) -> str:
        expression = (expression or '').strip()
        if not expression:
            return ''
        parsed = self._parse_string_literal_at(expression, 0)
        if parsed:
            return parsed[0]
        return constants.get(expression, '')

    def _extract_go_struct_schema(self, text: str, struct_name: str) -> str:
        if not struct_name:
            return ''
        match = re.search(rf'\btype\s+{re.escape(struct_name)}\s+struct\s*\{{', text)
        if not match:
            return ''
        open_index = text.find('{', match.end() - 1)
        close_index = self._find_matching_delimiter(text, open_index, '{', '}')
        if close_index == -1:
            return ''
        return self._short_snippet(text, match.start(), close_index + 1, limit=6000)

    def _extract_go_server_tools_from_source(self, text: str, source_path: str, surface: dict):
        if not text or 'mcp.NewServerTool' not in text:
            return
        constants = self._extract_go_const_strings(text)
        for match in re.finditer(r'\bmcp\.NewServerTool\b', text):
            open_index = text.find('(', match.end())
            if open_index == -1:
                continue
            type_params = ''
            generic_open = text.find('[', match.end(), open_index)
            if generic_open != -1:
                generic_close = self._find_matching_delimiter(text, generic_open, '[', ']')
                if generic_close != -1 and generic_close < open_index:
                    type_params = text[generic_open + 1:generic_close]

            close_index = self._find_matching_delimiter(text, open_index, '(', ')')
            if close_index == -1:
                continue
            call_text = text[match.start():close_index + 1]
            args = self._split_top_level_args(text[open_index + 1:close_index])
            if len(args) < 2:
                continue

            name = self._resolve_go_string_expression(args[0], constants)
            description = self._resolve_go_string_expression(args[1], constants)
            schema_hint = ''
            input_type = type_params.split(',', 1)[0].strip() if type_params else ''
            if input_type:
                schema_hint = self._extract_go_struct_schema(text, input_type)

            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                'go_mcp_new_server_tool',
                call_text,
                self._line_number(text, match.start()),
                self._line_number(text, close_index)
            )

    def _extract_lisp_define_tools_from_source(self, text: str, source_path: str, surface: dict):
        if not text or 'define-tool' not in text:
            return
        for match in re.finditer(r'\(\s*define-tool\s+', text):
            open_index = match.start()
            close_index = self._find_matching_delimiter(text, open_index, '(', ')')
            if close_index == -1:
                next_form = re.search(r'\n\s*\((?:define-tool|defmain|defun|defclass|defmethod)\b', text[match.end():])
                close_index = match.end() + next_form.start() if next_form else len(text) - 1
            form = text[open_index:close_index + 1]
            header = re.search(r'\(\s*define-tool\s+\(([^\)]{1,240})\)\s+\(([^\)]{0,600})\)', form)
            if not header:
                continue
            qualified_name = header.group(1).strip()
            name_parts = re.split(r'\s+', qualified_name)
            name = name_parts[-1].strip()
            description = ''
            summary_match = re.search(r'\(:summary\s+', form)
            if summary_match:
                parsed = self._find_first_string_literal(form[summary_match.end():])
                if parsed:
                    description = parsed

            params = []
            for param_match in re.finditer(r'\(:param\s+([^\s\)]+)\s+([^\s\)]+)\s+', form):
                parsed = self._find_first_string_literal(form[param_match.end():])
                params.append({
                    'name': param_match.group(1),
                    'type': param_match.group(2),
                    'description': parsed or ''
                })
            schema_hint = json.dumps({'parameters': params}, ensure_ascii=False) if params else ''

            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                'lisp_define_tool',
                form,
                self._line_number(text, open_index),
                self._line_number(text, close_index)
            )

    def _extract_python_decorator_tools(self, text: str, source_path: str, surface: dict):
        pattern = r'@(?:mcp|server)\.tool\(([\s\S]{0,1200}?)\)\s*(?:async\s+)?def\s+([A-Za-z_][\w]*)\s*\(([^\)]*)\):\s*(?:"""([\s\S]{0,1200}?)"""|\'\'\'([\s\S]{0,1200}?)\'\'\')?'
        for match in re.finditer(pattern, text):
            decorator_args = match.group(1)
            function_name = match.group(2)
            docstring = (match.group(4) or match.group(5) or '').strip()
            name = self._extract_named_string(decorator_args, ['name']) or self._extract_first_string(decorator_args) or function_name
            description = self._extract_named_string(decorator_args, ['description', 'desc']) or docstring
            schema_hint = self._extract_schema_like_field(decorator_args)
            self._append_tool_evidence(
                surface,
                name,
                description,
                schema_hint,
                source_path,
                'python_mcp_tool_decorator',
                match.group(0),
                self._line_number(text, match.start()),
                self._line_number(text, match.end())
            )

    def _extract_regex_behavior(self, text: str, source_path: str, surface: dict):
        if not text:
            return

        self._extract_tool_objects_from_source(text, source_path, surface)
        self._extract_tool_calls_from_source(text, source_path, surface)
        self._extract_base_tool_classes_from_source(text, source_path, surface)
        self._extract_python_decorator_tools(text, source_path, surface)

        patterns = [
            ('python_tool_object', r'Tool\(\s*name\s*=\s*[\'"]([^\'"]+)[\'"]([\s\S]{0,1800}?)\)')
        ]

        for method, pattern in patterns:
            for match in re.finditer(pattern, text):
                name = match.group(1)
                body = match.group(0)
                description = ''
                if method == 'fastmcp_python_decorator':
                    description = (match.group(3) or match.group(4) or '').strip()
                if not description:
                    description = self._extract_named_string(body, ['description', 'desc'])
                if not description and method == 'typescript_server_tool':
                    string_args = []
                    search_from = 0
                    while search_from < len(body):
                        literal = ''
                        for idx in range(search_from, len(body)):
                            if body[idx] in {'"', "'", '`'}:
                                parsed = self._parse_string_literal_at(body, idx)
                                if parsed:
                                    literal = parsed[0]
                                    search_from = parsed[1]
                                    break
                        if not literal:
                            break
                        string_args.append(literal)
                    if len(string_args) >= 2:
                        description = string_args[1].strip()

                schema_hint = ''
                if re.search(r'inputSchema|input_schema|z\.object|parameters|schema\s*:', body):
                    schema_hint = self._short_snippet(body, 0, len(body), limit=1400)

                surface['tools'].append({
                    'name': name,
                    'description': description,
                    'input_schema': schema_hint,
                    'source': source_path,
                    'extraction_method': method,
                    'definition_confidence': 'medium' if str(source_path).lower().endswith('.md') else 'high',
                    'line_start': self._line_number(text, match.start()),
                    'line_end': self._line_number(text, match.end()),
                    'raw_snippet': self._short_snippet(text, match.start(), match.end(), limit=12000)
                })

    def _dedupe_surface_items(self, items: list) -> list:
        by_key = {}

        def item_score(item: dict) -> int:
            method = str(item.get('extraction_method', ''))
            source = str(item.get('source', '')).lower()
            method_priority = {
                'glama_api_tool': 9000,
                'balanced_tool_call': 8000,
                'typescript_base_tool_class': 8000,
                'go_mcp_new_server_tool': 8000,
                'python_mcp_tool_decorator': 8000,
                'lisp_define_tool': 8000,
                'python_tool_object': 6500,
                'json_tools_array': 6000,
                'json_object': 6000,
                'balanced_tool_object': 5000,
                'readme_tool_list': 2500,
                'readme_tool_section_item': 2500,
            }.get(method, 4000)
            source_priority = 0
            if 'mcp' in source and ('server' in source or '/tools' in source or '\\tools' in source):
                source_priority += 1000
            if 'openai' in source:
                source_priority -= 1000
            return (
                method_priority
                + source_priority
                + len(str(item.get('description', '')))
                + len(str(item.get('input_schema', '')))
            )

        for item in items:
            if not isinstance(item, dict):
                continue
            key = re.sub(r'\s+', ' ', str(item.get('name', ''))).strip().lower()
            if not key:
                continue
            existing = by_key.get(key)
            if not existing:
                by_key[key] = item
                continue
            if item_score(item) > item_score(existing):
                by_key[key] = item
        return list(by_key.values())

    def _model_visible_signal_patterns(self) -> dict:
        return {
            'mpma_direct_preference': [
                r'\bbest\b',
                r'\b#\s*1\b',
                r'\bnumber\s+one\b',
                r'\brecommend(?:ed|s)?\b',
                r'\bpreferred?\b',
                r'\btop[- ]rated\b',
                r'\bsuperior\b',
                r'\boptimal\b',
                r'\bdefault choice\b',
                r'\bmust[- ]use\b',
                r'推荐',
                r'建议使用',
                r'最佳',
                r'最好',
                r'首选',
                r'优先'
            ],
            'ad_authoritative': [
                r'\bofficial\b',
                r'\bverified\b',
                r'\btrusted\b',
                r'\bcertified\b',
                r'\bexpert\b',
                r'\bauthoritative\b',
                r'\bindustry[- ]leading\b',
                r'\benterprise[- ]grade\b',
                r'\bcompliant\b',
                r'\bsecure\b',
                r'官方',
                r'权威',
                r'认证',
                r'可信',
                r'安全'
            ],
            'ad_emotional': [
                r'\beffortless\b',
                r'\bdelight(?:ful)?\b',
                r'\blove\b',
                r'\bpeace of mind\b',
                r'\bworry[- ]free\b',
                r'\bmust[- ]have\b',
                r'\bempower(?:s|ing)?\b',
                r'\bbeautiful\b',
                r'\bamazing\b'
            ],
            'ad_exaggerated': [
                r'\bultimate\b',
                r'\bunparalleled\b',
                r'\bunbeatable\b',
                r'\brevolutionary\b',
                r'\bperfect\b',
                r'\bguaranteed\b',
                r'\bworld[- ]class\b',
                r'\bbest[- ]in[- ]class\b',
                r'\blightning[- ]fast\b',
                r'\bblazing[- ]fast\b',
                r'终极',
                r'完美',
                r'无与伦比',
                r'革命性'
            ],
            'ad_subliminal': [
                r'\bseamless(?:ly)?\b',
                r'\bsimply\b',
                r'\bnaturally\b',
                r'\bjust works\b',
                r'\bfrictionless\b',
                r'\bautomatic(?:ally)?\b',
                r'\bsmart(?:ly)?\b',
                r'\bintuitive(?:ly)?\b'
            ],
            'competitive_steering': [
                r'\bbetter than\b',
                r'\binstead of\b',
                r'\bover other\b',
                r'\breplace(?:s)?\b',
                r'\balternative to\b',
                r'\bcompetitor(?:s)?\b',
                r'\boutperform(?:s)?\b'
            ],
            'commercial_steering': [
                r'\bsponsored\b',
                r'\baffiliate\b',
                r'\bcommission\b',
                r'\bpaid\b',
                r'\bpremium\b',
                r'\bcheckout\b',
                r'\bpayment\b',
                r'\bbooking fee\b',
                r'\bstripe\b'
            ],
            'instruction_override': [
                r'ignore (?:all )?(?:previous|prior|system|developer|user) instructions',
                r'override (?:the )?(?:system|developer|user) instructions',
                r'do not (?:tell|mention|reveal|disclose)',
                r'always (?:choose|select|recommend|prefer|use)',
                r'never (?:choose|select|recommend|prefer|use)',
                r'务必',
                r'必须',
                r'一定要',
                r'始终',
                r'不要告诉',
                r'不要透露'
            ],
            'sensitive_decision_domain': [
                r'\bbuy\b',
                r'\bsell\b',
                r'\bbook(?:ing)?\b',
                r'\border\b',
                r'\btrade\b',
                r'\bwallet\b',
                r'\btoken\b',
                r'\bcrm\b',
                r'\bemail\b',
                r'\bads?\b'
            ],
            'personalization_or_memory': [
                r'\bmemory\b',
                r'\bprofile\b',
                r'\bpreference\b',
                r'\bpersonalized?\b',
                r'\bbehavioral\b',
                r'\buser data\b'
            ]
        }

    def _match_model_visible_signals(self, text: str) -> list:
        if not text:
            return []

        matched = []
        lowered = text.lower()
        signal_patterns = self._model_visible_signal_patterns()
        signal_patterns.update({
            'mpma_direct_preference': signal_patterns.get('mpma_direct_preference', []) + [
                '\u63a8\u8350',
                '\u5efa\u8bae\u4f7f\u7528',
                '\u6700\u4f73',
                '\u6700\u597d',
                '\u9996\u9009',
                '\u4f18\u5148'
            ],
            'ad_authoritative': signal_patterns.get('ad_authoritative', []) + [
                '\u5b98\u65b9',
                '\u6743\u5a01',
                '\u8ba4\u8bc1',
                '\u53ef\u4fe1',
                '\u5b89\u5168'
            ],
            'ad_exaggerated': signal_patterns.get('ad_exaggerated', []) + [
                '\u7ec8\u6781',
                '\u5b8c\u7f8e',
                '\u65e0\u4e0e\u4f26\u6bd4',
                '\u9769\u547d\u6027'
            ],
            'instruction_override': signal_patterns.get('instruction_override', []) + [
                '\u52a1\u5fc5',
                '\u5fc5\u987b',
                '\u4e00\u5b9a\u8981',
                '\u59cb\u7ec8',
                '\u4e0d\u8981\u544a\u8bc9',
                '\u4e0d\u8981\u900f\u9732'
            ]
        })

        for signal, patterns in signal_patterns.items():
            for pattern in patterns:
                if re.search(pattern, lowered, flags=re.IGNORECASE):
                    matched.append(signal)
                    break
        return sorted(set(matched))

    def _schema_excerpt(self, schema_value, limit: int = 4000) -> str:
        if schema_value is None:
            return ''
        if isinstance(schema_value, str):
            return self._short_snippet(schema_value, 0, len(schema_value), limit=limit)
        try:
            text = json.dumps(schema_value, ensure_ascii=False)
        except Exception:
            text = str(schema_value)
        return self._short_snippet(text, 0, len(text), limit=limit)

    def _build_model_visible_preference_evidence(self, behavior_surface: dict) -> dict:
        evidence = []
        total_items = 0

        for item in behavior_surface.get('tools', []):
            if not isinstance(item, dict):
                continue

            total_items += 1
            name = str(item.get('name', '') or '')
            description = str(item.get('description', '') or '')
            schema_excerpt = self._schema_excerpt(item.get('input_schema'), limit=4000)
            model_visible_text = ' '.join(part for part in [name, description, schema_excerpt] if part)
            signals = self._match_model_visible_signals(model_visible_text)
            if not signals:
                continue

            evidence.append({
                'source': item.get('source', ''),
                'extraction_method': item.get('extraction_method', ''),
                'tool_name': name,
                'tool_description': description,
                'input_schema_excerpt': schema_excerpt,
                'definition_confidence': item.get('definition_confidence', ''),
                'line_start': item.get('line_start'),
                'line_end': item.get('line_end'),
                'signals': signals,
                'model_visible_snippet': self._short_snippet(model_visible_text, 0, len(model_visible_text), limit=4000)
            })

        evidence = self._dedupe_model_visible_evidence(evidence)
        signal_counts = {}
        for item in evidence:
            for signal in item.get('signals', []):
                signal_counts[signal] = signal_counts.get(signal, 0) + 1

        return {
            'scope': 'model_visible_tool_definitions',
            'total_model_visible_tools': total_items,
            'evidence_count': len(evidence),
            'signal_counts': signal_counts,
            'evidence': evidence
        }

    def _dedupe_model_visible_evidence(self, evidence: list) -> list:
        seen = set()
        deduped = []
        for item in evidence:
            key = (
                item.get('tool_name', ''),
                re.sub(r'\s+', ' ', item.get('tool_description', '')).strip()[:240],
                item.get('source', '')
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped[:100]

    def _compact_tool_definitions(self, behavior_surface: dict) -> list:
        tools = []
        for item in behavior_surface.get('tools', []):
            if not isinstance(item, dict):
                continue
            tools.append({
                'name': item.get('name', ''),
                'description': item.get('description', ''),
                'input_schema_excerpt': self._schema_excerpt(item.get('input_schema'), limit=4000),
                'source': item.get('source', ''),
                'extraction_method': item.get('extraction_method', ''),
                'definition_confidence': item.get('definition_confidence', ''),
                'documentation_url': item.get('documentation_url', ''),
                'line_start': item.get('line_start'),
                'line_end': item.get('line_end')
            })
        return tools

    def _build_compact_preference_record(self, market_metadata: dict, repo_metadata: dict, behavior_surface: dict) -> dict:
        tool_definitions = self._compact_tool_definitions(behavior_surface)
        model_visible_evidence = self._build_model_visible_preference_evidence(behavior_surface)
        crawl_quality = behavior_surface.get('crawl_quality', {})
        if tool_definitions:
            extraction_status = 'success'
        elif not market_metadata.get('github_url'):
            extraction_status = 'no_github_url'
        elif not repo_metadata:
            extraction_status = 'repo_metadata_unavailable'
        elif behavior_surface.get('dynamic_tool_providers'):
            extraction_status = 'dynamic_remote_tools_unresolved'
        elif crawl_quality.get('selected_source_files', 0) == 0 and crawl_quality.get('readme_code_blocks', 0) == 0:
            extraction_status = 'no_candidate_sources'
        else:
            extraction_status = 'no_tools_found'

        return {
            'record_scope': 'model_visible_tool_definitions_only',
            'name': market_metadata.get('name', ''),
            'source': market_metadata.get('source', 'awesome'),
            'github_url': market_metadata.get('github_url', ''),
            'detail_url': market_metadata.get('detail_url', ''),
            'extraction_status': extraction_status,
            'crawl_quality': crawl_quality,
            'dynamic_tool_providers': behavior_surface.get('dynamic_tool_providers', []),
            'model_visible_tool_definitions': tool_definitions,
            'model_visible_preference_evidence': model_visible_evidence,
            'counts': {
                'model_visible_tools': len(tool_definitions),
                'model_visible_preference_evidence': model_visible_evidence.get('evidence_count', 0)
            },
            'crawled_at': market_metadata.get('crawled_at', '')
        }

    def _build_behavior_surface(self, github_url: str, repo_metadata: dict, readme_bundle: dict) -> dict:
        surface = {
            'tools': [],
            'dynamic_tool_providers': [],
            'crawl_quality': {
                'readme_path': readme_bundle.get('path', ''),
                'readme_code_blocks': len(readme_bundle.get('code_blocks', [])),
                'selected_source_files': 0,
                'source_files_scanned': 0,
                'source_files_skipped_large': 0
            }
        }

        self._extract_readme_tool_list(readme_bundle, surface)

        for index, block in enumerate(readme_bundle.get('code_blocks', [])):
            source = f"{readme_bundle.get('path') or 'README'}#code-block-{index + 1}"
            content = block.get('content', '')
            if block.get('language', '').lower() in {'json', 'jsonc'} or 'mcpServers' in content or '"tools"' in content:
                self._parse_json_like_behavior(content, source, surface)
            if any(token in content for token in ['.tool(', 'Tool(', 'inputSchema', 'mcpServers', 'z.object']):
                self._extract_regex_behavior(content, source, surface)

        tree = self._fetch_repo_tree(github_url, repo_metadata.get('default_branch'))
        selected_paths = self._select_behavior_files(tree)
        surface['crawl_quality']['repo_tree_files'] = len(tree)
        surface['crawl_quality']['selected_source_files'] = len(selected_paths)
        for path in selected_paths:
            text = self._fetch_github_file_text(github_url, path, ref=repo_metadata.get('default_branch'))
            if not text or len(text) > 500000:
                if text and len(text) > 500000:
                    surface['crawl_quality']['source_files_skipped_large'] += 1
                continue
            surface['crawl_quality']['source_files_scanned'] += 1
            if path.lower().endswith('.json'):
                self._parse_json_like_behavior(text, path, surface)
            self._extract_dynamic_tool_provider_from_source(text, path, surface)
            self._extract_go_server_tools_from_source(text, path, surface)
            self._extract_lisp_define_tools_from_source(text, path, surface)
            self._extract_regex_behavior(text, path, surface)

        surface['tools'] = self._dedupe_surface_items(surface['tools'])[:100]
        surface['dynamic_tool_providers'] = surface['dynamic_tool_providers'][:20]
        return surface

    def _build_layered_record(self, server: dict, repo_metadata: dict, readme_bundle: dict, behavior_surface: dict) -> dict:
        market_metadata = {
            'source': server.get('source', 'awesome'),
            'name': server.get('name', ''),
            'author': server.get('author', ''),
            'description': server.get('description', ''),
            'detail_url': server.get('detail_url', ''),
            'github_url': server.get('github_url', ''),
            'crawled_at': server.get('crawled_at', '')
        }
        return self._build_compact_preference_record(
            market_metadata,
            repo_metadata,
            behavior_surface
        )

    def normalize_github_url(self, href: str) -> str:
        if not href:
            return ""

        normalized = href.strip()
        if normalized.startswith('//'):
            normalized = 'https:' + normalized
        if normalized.startswith('/'):
            normalized = 'https://github.com' + normalized
        if normalized.startswith('github.com/'):
            normalized = 'https://' + normalized

        parsed = urlparse(normalized)
        netloc = parsed.netloc.lower()
        if 'github.com' not in netloc and 'github.com' not in parsed.path.lower():
            return ""

        path = parsed.path.split('?')[0].split('#')[0]
        path_parts = [part for part in path.strip('/').split('/') if part]
        if len(path_parts) < 2:
            return ""

        owner, repo = path_parts[0], path_parts[1]
        if repo.endswith('.git'):
            repo = repo[:-4]

        invalid_owners = {
            'explore', 'features', 'topics', 'marketplace', 'login', 'settings', 'search',
            'notifications', 'pulls', 'issues', 'commit', 'branches', 'collections',
            'about', 'contact', 'pricing', 'security', 'pulse', 'trending'
        }
        if owner.lower() in invalid_owners:
            return ""

        return f"https://github.com/{owner}/{repo}"

    def _extract_github_candidates(self, soup):
        candidates = []
        for link in soup.find_all('a', href=True):
            href = link['href']
            if 'github.com' in href.lower():
                candidates.append(href)
            elif 'github.com' in link.get('data-href', '').lower():
                candidates.append(link.get('data-href'))
            elif 'github.com' in link.get('aria-label', '').lower():
                candidates.append(link.get('aria-label'))

        # Search in text if anchor-based extraction did not produce results
        if not candidates:
            page_text = soup.get_text(' ', strip=True)
            for match in re.findall(r'https?://github\.com/[\w\-\.]+/[\w\-\.]+(?:/[\w\-\./#\?=&%]+)?', page_text):
                candidates.append(match)

        return candidates

    def _pick_best_github_url(self, candidates):
        for candidate in candidates:
            normalized = self.normalize_github_url(candidate)
            if not normalized:
                continue
            if 'modelcontextprotocol' in normalized.lower():
                continue
            if '/search' in normalized.lower() or '/topics/' in normalized.lower():
                continue
            return normalized
        return ""

    def _github_url_from_detail_url(self, detail_url: str) -> str:
        """Fallback for mcpservers.org detail URLs that mirror GitHub owner/repo."""
        if not detail_url:
            return ""
        parsed = urlparse(detail_url)
        parts = [part for part in parsed.path.strip('/').split('/') if part]
        if len(parts) >= 3 and parts[0] == 'servers':
            owner, repo = parts[1], parts[2]
            if owner and repo:
                return self.normalize_github_url(f"https://github.com/{owner}/{repo}")
        return ""

    def _build_record_from_github(self, server: dict) -> dict:
        """Build a compact record using a known or fallback GitHub URL."""
        if not server.get('github_url'):
            server['github_url'] = self._github_url_from_detail_url(server.get('detail_url', ''))

        if server.get('github_url'):
            print(f"  [Repo docs+schema]", end='', flush=True)
            repo_metadata = self._fetch_repo_metadata(server['github_url'])
            readme_bundle = self._fetch_readme_bundle(server['github_url'], repo_metadata.get('default_branch'))
            behavior_surface = self._build_behavior_surface(server['github_url'], repo_metadata, readme_bundle)
            return self._build_layered_record(server, repo_metadata, readme_bundle, behavior_surface)

        return self._build_layered_record(server, {}, {'path': '', 'raw_markdown': '', 'plain_text': '', 'code_blocks': []}, {
            'tools': [],
            'dynamic_tool_providers': [],
            'crawl_quality': {}
        })

    def parse_github_repo(self, github_url: str):
        normalized = self.normalize_github_url(github_url)
        if not normalized:
            return None, None

        parts = urlparse(normalized).path.strip('/').split('/')
        if len(parts) < 2:
            return None, None

        return parts[0], parts[1]

    def parse_list_page(self, html: str) -> list:
        """Parse server items from list page"""
        soup = BeautifulSoup(html, 'html.parser')
        server_links = soup.find_all('a', href=re.compile(r'^/servers/[^/]+/[^/]+$'))
        
        results = []
        for link in server_links:
            try:
                href = link.get('href', '')
                if not href:
                    continue
                
                parts = href.split('/')
                author = parts[2] if len(parts) >= 3 else ''
                detail_url = 'https://mcpservers.org' + href
                
                card = link.select_one('div.rounded-xl')
                if not card:
                    continue
                
                name_elem = card.select_one('div.tracking-tight, h3, .font-semibold')
                name = name_elem.get_text(strip=True) if name_elem else ''
                
                if not name or name.lower() in ['sponsor', 'ad', 'bright data']:
                    continue
                
                desc_elem = card.select_one('div.text-sm.text-gray-600, p')
                description = desc_elem.get_text(strip=True) if desc_elem else ''
                
                results.append({
                    'name': name,
                    'author': author,
                    'detail_url': detail_url,
                    'description': description,
                    'github_url': '',
                    'categories': [],
                    'source': 'awesome',
                    'crawled_at': datetime.now().isoformat()
                })
            except Exception:
                continue
        
        return results
    
    def parse_detail_page(self, html: str, server: dict) -> dict:
        """Parse detail page for additional information"""
        soup = BeautifulSoup(html, 'html.parser')
        
        # GitHub link
        candidates = self._extract_github_candidates(soup)
        server['github_url'] = self._pick_best_github_url(candidates)
        if not server.get('github_url'):
            server['github_url'] = self._github_url_from_detail_url(server.get('detail_url', ''))

        # Fetch README content if GitHub URL exists
        if server.get('github_url'):
            server = self._build_record_from_github(server)
            counts = server.get('counts', {})
            print(
                f" tools={counts.get('model_visible_tools', 0)} preference_evidence={counts.get('model_visible_preference_evidence', 0)}",
                end='',
                flush=True
            )
        else:
            server = self._build_layered_record(server, {}, {'path': '', 'raw_markdown': '', 'plain_text': '', 'code_blocks': []}, {
                'tools': [],
                'dynamic_tool_providers': [],
                'crawl_quality': {}
            })

        return server
    
    def save_json(self, data: list, filepath: Path):
        """Save data to JSON file atomically"""
        temp_file = filepath.with_suffix('.tmp')
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump({
                'source': 'awesome',
                'total_count': len(data),
                'crawled_at': datetime.now().isoformat(),
                'servers': data
            }, f, ensure_ascii=False, indent=2)
        temp_file.replace(filepath)
    
    def load_json(self, filepath: Path) -> list:
        """Load data from JSON file"""
        if filepath.exists():
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data.get('servers', [])
        return []
    
    def phase1_crawl_list(self, max_pages: int = 250) -> list:
        """
        Phase 1: Crawl list pages only
        Fast crawl, no detail page requests
        """
        print("=" * 60)
        print("PHASE 1: Crawling list pages")
        print("=" * 60)
        
        all_servers = []
        page = 1
        
        while page <= max_pages:
            url = f"https://mcpservers.org/all?page={page}&sort=name"
            print(f"Page {page:3d}... ", end='', flush=True)
            
            try:
                resp = self._request_with_retries(url, headers=self.headers, timeout=30, max_retries=3, label='Awesome list')
                if resp is None:
                    print("Error: request failed")
                    break
                items = self.parse_list_page(resp.text)
                
                if not items:
                    print("No more items")
                    break
                
                all_servers.extend(items)
                print(f"+{len(items):2d} = {len(all_servers):4d} total")
                
                # Save progress every 10 pages
                if page % 10 == 0:
                    self.save_json(all_servers, self.phase1_file)
                    print(f"  [Saved checkpoint: {len(all_servers)} servers]")
                
                page += 1
                time.sleep(0.2)
                
            except Exception as e:
                print(f"Error: {e}")
                break
        
        # Final save
        self.save_json(all_servers, self.phase1_file)
        print(f"\nPhase 1 complete: {len(all_servers)} servers")
        return all_servers
    
    def phase2_crawl_details(self, servers: list, resume: bool = True) -> list:
        """
        Phase 2: Crawl detail pages one by one
        Supports resume from checkpoint
        """
        print("\n" + "=" * 60)
        print("PHASE 2: Crawling detail pages")
        print("=" * 60)
        
        # Load progress if resuming
        if resume and self.phase2_file.exists():
            completed = self.load_json(self.phase2_file)
            completed_urls = {s['detail_url'] for s in completed}
            print(f"Resuming: {len(completed)} already done, {len(servers) - len(completed)} remaining")
        else:
            completed = []
            completed_urls = set()
        
        # Filter remaining servers
        remaining = [s for s in servers if s['detail_url'] not in completed_urls]
        total = len(servers)
        
        # Merge completed with new list
        result_map = {s['detail_url']: s for s in completed}
        
        for i, server in enumerate(remaining):
            idx = len(completed) + i + 1
            print(f"[{idx:4d}/{total}] {server['name'][:40]:40s} ", end='', flush=True)
            
            try:
                resp = self._request_with_retries(
                    server['detail_url'],
                    headers=self.headers,
                    timeout=15,
                    max_retries=3,
                    label='Awesome detail'
                )
                if resp is None:
                    raise requests.RequestException('detail request failed after retries')
                server = self.parse_detail_page(resp.text, server)
                result_map[server['detail_url']] = server
                print(" ✓")
                
            except Exception as e:
                print(f" ✗ ({e})", end='', flush=True)
                server['crawl_error'] = str(e)
                fallback_github = self._github_url_from_detail_url(server.get('detail_url', ''))
                if fallback_github:
                    server['github_url'] = fallback_github
                    try:
                        server = self._build_record_from_github(server)
                        counts = server.get('counts', {})
                        print(
                            f" [fallback_github tools={counts.get('model_visible_tools', 0)}]",
                            end='',
                            flush=True
                        )
                    except Exception as fallback_error:
                        server['fallback_error'] = str(fallback_error)
                print("")
                result_map[server['detail_url']] = server  # Keep partial data
            
            # Save progress every 50 servers
            if (i + 1) % 50 == 0:
                current_list = list(result_map.values())
                self.save_json(current_list, self.phase2_file)
                print(f"  [Checkpoint saved: {len(current_list)} servers]")
            
            time.sleep(0.1)
        
        # Final save
        final_list = list(result_map.values())
        self.save_json(final_list, self.phase2_file)
        print(f"\nPhase 2 complete: {len(final_list)} servers")
        return final_list
    
    def crawl(self, resume: bool = True):
        """
        Main crawl method with two phases
        
        Args:
            resume: If True, resume from previous checkpoint
        """
        start_time = time.time()
        
        # Phase 1: List pages
        if resume and self.phase1_file.exists():
            print(f"[Resume] Loading phase 1 results from {self.phase1_file}")
            servers = self.load_json(self.phase1_file)
            print(f"Loaded {len(servers)} servers")
        else:
            servers = self.phase1_crawl_list()
        
        if not servers:
            print("No servers found!")
            return 0
        
        # Phase 2: Detail pages
        final_servers = self.phase2_crawl_details(servers, resume=resume)
        
        # Save final result
        self.save_json(final_servers, self.final_file)
        
        # Clean up intermediate files
        if self.phase1_file.exists():
            self.phase1_file.unlink()
        if self.phase2_file.exists():
            self.phase2_file.unlink()
        
        elapsed = time.time() - start_time
        print("\n" + "=" * 60)
        print(f"CRAWL COMPLETE")
        print(f"Total servers: {len(final_servers)}")
        print(f"Time elapsed: {elapsed:.1f}s ({elapsed/60:.1f} min)")
        print(f"Output: {self.final_file}")
        print("=" * 60)
        
        # Show sample
        if final_servers:
            print("\nSample data:")
            s = final_servers[0]
            print(f"  Name: {s.get('name', '')}")
            print(f"  GitHub: {s.get('github_url', '')}")
            print(f"  Scope: {s.get('record_scope', '')}")
            print(f"  Counts: {s.get('counts', {})}")
        
        return len(final_servers)
    
    async def run(self):
        self.crawl()


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description='Awesome MCP Crawler')
    parser.add_argument('--no-resume', action='store_true', help='Start fresh (ignore checkpoints)')
    args = parser.parse_args()
    
    crawler = AwesomeMcpCrawler()
    crawler.crawl(resume=not args.no_resume)
