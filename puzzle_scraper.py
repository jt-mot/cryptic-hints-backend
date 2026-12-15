"""
Guardian Cryptic Puzzle Scraper - Enhanced Version

Fetches puzzles from Guardian and extracts hints from fifteensquared.net
With improved timeout handling and retry logic
"""

import os
import requests
from bs4 import BeautifulSoup
import json
import re
import time
from datetime import datetime
from typing import Dict, List, Optional

from enhanced_hints import EnhancedHintGenerator, AuthorStyleDetector
from grid_builder import GridBuilder



# A complete, current browser header set. The old truncated User-Agent
# ("...AppleWebKit/537.36" with no browser name) is a common bot-filter trigger.
BROWSER_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'en-GB,en;q=0.9',
}


class GuardianScraper:
    """Scrapes puzzle data from Guardian website"""

    # Supported puzzle types and their URL paths
    PUZZLE_TYPES = {
        'cryptic': 'cryptic',
        'quiptic': 'quiptic',
    }

    API_URL = "https://content.guardianapis.com/crosswords/{path}/{number}"

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)

    def fetch_puzzle(self, puzzle_number: str, puzzle_type: str = 'cryptic') -> Optional[Dict]:
        """Fetch a puzzle from the Guardian.

        Tries the public puzzle page first. If the Guardian blocks it (403/429)
        or the page has no crossword data, falls back to the official Guardian
        Content API, which needs a free key in GUARDIAN_API_KEY.

        Args:
            puzzle_number: The puzzle number to fetch
            puzzle_type: 'cryptic' or 'quiptic'
        """
        if puzzle_type not in self.PUZZLE_TYPES:
            return {'error': f'Unknown puzzle type: {puzzle_type}'}

        url_path = self.PUZZLE_TYPES[puzzle_type]
        page_error = None
        puzzle_data = self._fetch_from_page(url_path, puzzle_number)
        if isinstance(puzzle_data, str):
            page_error, puzzle_data = puzzle_data, None

        if puzzle_data is None:
            print(f"Guardian page unavailable ({page_error}) - trying Guardian Content API")
            puzzle_data = self._fetch_from_api(url_path, puzzle_number)
            if isinstance(puzzle_data, str):
                return {'error': f'Guardian page: {page_error}. Guardian API: {puzzle_data}'}

        result = self._build_result(puzzle_data, puzzle_number, puzzle_type)
        print(f"✓ Successfully fetched {len(result['clues'])} clues from Guardian")
        return result

    def _fetch_from_page(self, url_path: str, puzzle_number: str):
        """Return crossword data dict from the puzzle web page, or an error string."""
        url = f"https://www.theguardian.com/crosswords/{url_path}/{puzzle_number}"
        error = 'unknown error'
        for attempt in range(3):
            try:
                print(f"Fetching {url} (attempt {attempt + 1}/3)")
                response = self.session.get(url, timeout=30)
                if response.status_code in (401, 403, 429):
                    # Blocked - retrying straight away won't help
                    return f'blocked by Guardian (HTTP {response.status_code})'
                response.raise_for_status()

                soup = BeautifulSoup(response.content, 'html.parser')
                island = soup.find('gu-island', attrs={'name': 'CrosswordComponent'})
                if not island or not island.get('props'):
                    return 'could not find crossword data on page'
                return json.loads(island['props']).get('data', {})

            except requests.exceptions.Timeout:
                error = 'timed out'
            except Exception as e:
                error = str(e)
            print(f"   Guardian page error: {error}")
            if attempt < 2:
                time.sleep(2)
        return error

    def _fetch_from_api(self, url_path: str, puzzle_number: str):
        """Return crossword data dict from the Guardian Content API, or an error string."""
        api_key = os.environ.get('GUARDIAN_API_KEY')
        if not api_key:
            return ('GUARDIAN_API_KEY is not set (get a free key at '
                    'https://open-platform.theguardian.com/access/)')
        url = self.API_URL.format(path=url_path, number=puzzle_number)
        try:
            response = requests.get(url, params={'api-key': api_key, 'show-fields': 'all'},
                                    timeout=30)
            if response.status_code in (401, 403):
                return f'API key rejected (HTTP {response.status_code})'
            if response.status_code == 404:
                return 'puzzle not found'
            response.raise_for_status()
            content = response.json().get('response', {}).get('content', {})
            crossword = content.get('crossword')
            if not crossword or not crossword.get('entries'):
                return f'no crossword data in API response (keys: {sorted(content)[:15]})'
            return crossword
        except Exception as e:
            return str(e)

    def _build_result(self, puzzle_data: Dict, puzzle_number: str, puzzle_type: str) -> Dict:
        """Normalise crossword data (from the page or the API) into our format."""
        publication_name = 'Guardian Quiptic' if puzzle_type == 'quiptic' else 'Guardian'
        entries = puzzle_data.get('entries', [])
        for entry in entries:
            # The API may use upper-case directions; the page uses lower-case
            entry['direction'] = str(entry.get('direction', 'across')).lower()

        result = {
            'publication': publication_name,
            'puzzle_type': puzzle_type,
            'puzzle_number': str(puzzle_data.get('number', puzzle_number)),
            'setter': (puzzle_data.get('creator') or {}).get('name', 'Unknown'),
            'date': self._parse_date(puzzle_data.get('date')),
            'dimensions': puzzle_data.get('dimensions', {'rows': 15, 'cols': 15}),
            'entries': entries,  # Keep full entries for grid builder
            'clues': []
        }
        for entry in entries:
            result['clues'].append({
                'clue_number': str(entry.get('number', '')),
                'direction': entry['direction'],
                'clue_text': entry.get('clue', ''),
                'answer': entry.get('solution', ''),
                'enumeration': self._build_enumeration(entry)
            })
        return result

    def _parse_date(self, timestamp) -> str:
        # The page gives milliseconds; the API may give {"dateTime": ms, "iso8601": ...}
        if isinstance(timestamp, dict):
            timestamp = timestamp.get('dateTime') or timestamp.get('iso8601')
        if isinstance(timestamp, str):
            return timestamp[:10]
        if timestamp:
            try:
                dt = datetime.fromtimestamp(timestamp / 1000)
                return dt.strftime('%Y-%m-%d')
            except Exception:
                pass
        return datetime.now().strftime('%Y-%m-%d')

    def _build_enumeration(self, entry: Dict) -> str:
        """
        Build enumeration string from Guardian entry data.

        Guardian provides:
        - length: total length (e.g., 15)
        - separatorLocations: {"separator": [positions]} e.g., {",": [4]} means comma after position 4

        This converts to enumeration like "4, 11" or "3-2, 4"

        For linked/grouped clues (e.g. "1 and 5 across"), the separator position
        may equal the entry's length, leaving a trailing separator. We strip it.
        """
        length = entry.get('length', 0)
        separator_locations = entry.get('separatorLocations', {})

        if not separator_locations:
            # No separators - just return the length
            return str(length)

        # Build list of (position, separator) tuples
        breaks = []
        for separator, positions in separator_locations.items():
            for pos in positions:
                breaks.append((pos, separator))

        # Sort by position
        breaks.sort(key=lambda x: x[0])

        # Build enumeration string
        parts = []
        prev_pos = 0

        for pos, sep in breaks:
            word_len = pos - prev_pos
            if word_len > 0:
                parts.append(str(word_len))
                parts.append(sep + ' ' if sep == ',' else sep)  # Add space after comma
            prev_pos = pos

        # Add final part
        final_len = length - prev_pos
        if final_len > 0:
            parts.append(str(final_len))

        # Strip trailing separators (happens with linked/grouped clues where
        # the separator position equals the entry's length)
        result = ''.join(parts).strip()
        return result.rstrip(', -')


class FifteensquaredScraper:
    """Scrapes hint analysis from fifteensquared.net with robust error handling"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)

    @staticmethod
    def _match_definitions(hint_buffer, all_definitions_by_text):
        """Match HTML-extracted definitions to a clue's hint text."""
        matched = []
        hint_text_combined = ' '.join(hint_buffer)
        for def_text in all_definitions_by_text.values():
            if def_text in hint_text_combined:
                matched.append(def_text)
                break  # Only use the first matched definition per clue
        return matched

    def find_puzzle_post(self, puzzle_number: str, puzzle_type: str = 'cryptic') -> Optional[str]:
        """Search for puzzle post with retries

        Args:
            puzzle_number: The puzzle number to search for
            puzzle_type: 'cryptic' or 'quiptic'
        """
        # Quiptics have a different search pattern on fifteensquared
        if puzzle_type == 'quiptic':
            search_url = f"https://fifteensquared.net/?s=quiptic+{puzzle_number}"
        else:
            search_url = f"https://fifteensquared.net/?s=guardian+{puzzle_number}"
        
        for attempt in range(3):
            try:
                print(f"Searching fifteensquared... (attempt {attempt + 1}/3)")
                print(f"   URL: {search_url}")
                response = self.session.get(search_url, timeout=60)
                print(f"   Got response: {response.status_code}")
                response.raise_for_status()
                
                soup = BeautifulSoup(response.content, 'html.parser')
                
                # Method 1: Look in articles
                articles = soup.find_all('article')
                print(f"   Found {len(articles)} articles in search results")
                for article in articles:
                    title_elem = article.find(['h2', 'h1'])
                    if title_elem:
                        link = title_elem.find('a', href=True)
                        if link and puzzle_number in link['href']:
                            print(f"✓ Found post: {link['href']}")
                            return link['href']
                
                # Method 2: Look in all links
                links = soup.find_all('a', href=True)
                # Match pattern based on puzzle type
                url_pattern = f'quiptic-{puzzle_number}' if puzzle_type == 'quiptic' else f'guardian-{puzzle_number}'
                for link in links:
                    href = link.get('href', '')
                    if url_pattern in href.lower() and 'fifteensquared.net' in href:
                        print(f"✓ Found post: {href}")
                        return href
                
                print("✗ No fifteensquared post found")
                return None
                
            except requests.exceptions.Timeout:
                print(f"⏱️ Fifteensquared timeout on attempt {attempt + 1}/3")
                if attempt < 2:
                    print("   Waiting 3 seconds before retry...")
                    time.sleep(3)
            except Exception as e:
                print(f"Error: {e}")
                if attempt < 2:
                    time.sleep(3)
        
        print("✗ Could not reach fifteensquared after 3 attempts")
        return None
    
    def fetch_hints(self, url: str, prefetched_content: str = None) -> Dict[str, List[str]]:
        """Fetch hints from post with retry logic and flexible parsing.

        Args:
            url: The fifteensquared post URL
            prefetched_content: If provided, skip the HTTP fetch and parse this HTML directly
        """
        for attempt in range(3):
            try:
                if prefetched_content and attempt == 0:
                    print(f"Parsing hints from pre-fetched content...")
                    raw_html = prefetched_content
                else:
                    print(f"Fetching hints from post... (attempt {attempt + 1}/3)")
                    response = self.session.get(url, timeout=60)
                    response.raise_for_status()
                    raw_html = response.content

                soup = BeautifulSoup(raw_html, 'html.parser')
                content = soup.find(['div', 'article'], class_=lambda x: x and 'entry-content' in str(x))
                if not content:
                    content = soup.find('article')
                
                if not content:
                    print("⚠️  Could not find main content area")
                    return {}
                
                hints_map = {}
                current_direction = None

                # Extract ALL definitions from entire content (underlined spans)
                all_definitions_by_text = {}
                styled_spans = content.find_all('span', style=True)

                for span in styled_spans:
                    style = span.get('style', '').lower()
                    if 'underline' in style:
                        def_text = span.get_text().strip()
                        if len(def_text) > 2 and def_text.lower() not in ('underlined', 'across', 'down'):
                            all_definitions_by_text[def_text] = def_text

                print(f"   Found {len(all_definitions_by_text)} underlined definitions")

                full_text = content.get_text()
                lines = [line.strip() for line in full_text.split('\n') if line.strip()]

                print(f"   Processing {len(lines)} lines of text...")

                # Reusable pattern: ALL CAPS answer with optional enumeration
                # Matches: "ANTELOPE", "ANTELOPE (8)", "SALT AND PEPPER (4,3,6)"
                _ANSWER_LINE_RE = r'^([A-Z][A-Z\s\-\'/]+?)(?:\s*\([0-9,.\s\-]+\))?\s*$'

                # Helper: checks if a line looks like the start of a new clue
                def _is_clue_start(ln):
                    # Just a number (1-99): "1" or "12a"
                    if re.match(r'^\d{1,2}[a-z]?$', ln):
                        return True
                    # Number + period + space + text: "4. Fuss follows..."
                    if re.match(r'^\d{1,2}\.\s+\S', ln):
                        return True
                    # Number + all-caps answer (with optional enumeration)
                    # "1a ANTELOPE" or "1a ANTELOPE (8)"
                    if re.match(r'^\d{1,2}[a-z]?\s+[A-Z][A-Z\s\-\'/]+', ln):
                        return True
                    # Number + clue text starting with capital (Format B)
                    # "1 Animal bound on stake" but NOT "3 letter abbreviation..."
                    if re.match(r'^\d{1,2}[a-z]?\s+[A-Z][a-z]', ln):
                        return True
                    return False

                # Helper: collect explanation lines starting from index j
                def _collect_explanation(j):
                    buf = []
                    skip_phrases = ['posted', 'comment', 'tagged', 'bookmark',
                                   'permalink', 'navigation', 'leave a reply',
                                   'you must be logged', 'fill in your details',
                                   'the puzzle may be found']
                    while j < len(lines):
                        nl = lines[j]
                        if re.match(r'^(ACROSS|DOWN)$', nl, re.IGNORECASE):
                            break
                        if _is_clue_start(nl):
                            break
                        if not any(skip in nl.lower() for skip in skip_phrases):
                            if len(nl) > 10:
                                buf.append(nl)
                        j += 1
                    return buf, j

                def _store_clue(clue_num, answer_text, hint_buffer, fmt_label=''):
                    clue_id = f"{clue_num}-{current_direction}"
                    label = f" ({fmt_label})" if fmt_label else ""
                    print(f"   Found clue{label}: {clue_id} - {answer_text}")

                    matched_definitions = self._match_definitions(
                        hint_buffer, all_definitions_by_text)

                    if hint_buffer:
                        hints_map[clue_id] = {
                            'text': hint_buffer,
                            'definitions': matched_definitions
                        }
                        if matched_definitions:
                            print(f"      -> {len(hint_buffer)} hint lines, {len(matched_definitions)} definitions: {matched_definitions}")
                        else:
                            print(f"      -> {len(hint_buffer)} hint lines, 0 definitions")

                i = 0
                while i < len(lines):
                    line = lines[i]

                    # Check for direction marker
                    if re.match(r'^(ACROSS|DOWN)$', line, re.IGNORECASE):
                        current_direction = line.lower()
                        print(f"   Found direction: {current_direction}")
                        i += 1
                        continue

                    if not current_direction:
                        i += 1
                        continue

                    # Try to match a clue starting on this line
                    clue_num = None
                    answer_text = None
                    explanation_start = None

                    # Format A: Number alone, answer on next line
                    #   "1"
                    #   "ANTELOPE" or "ANTELOPE (8)"
                    #   "A charade of..."
                    if re.match(r'^\d+[a-z]?$', line):
                        if i + 1 < len(lines):
                            m_ans = re.match(_ANSWER_LINE_RE, lines[i + 1])
                            if m_ans:
                                clue_num = line
                                answer_text = m_ans.group(1).strip()
                                explanation_start = i + 2

                    # Format B: Number + clue text, answer on next line
                    #   "1 Animal bound on stake"
                    #   "ANTELOPE" or "ANTELOPE (8)"
                    #   "A charade of..."
                    if not clue_num:
                        m = re.match(r'^(\d+[a-z]?)\s+\S', line)
                        if m and i + 1 < len(lines):
                            next_line = lines[i + 1]
                            m_ans = re.match(_ANSWER_LINE_RE, next_line)
                            if m_ans:
                                clue_num = m.group(1)
                                answer_text = m_ans.group(1).strip()
                                explanation_start = i + 2

                    # Format C: Number + all-caps answer (with optional enumeration) on same line
                    #   "1a ANTELOPE" or "1a ANTELOPE (8)"
                    #   "A charade of..."
                    if not clue_num:
                        m = re.match(r'^(\d+[a-z]?)\s+([A-Z][A-Z\s\-\'/]+?)(?:\s*\([0-9,.\s\-]+\))?\s*$', line)
                        if m:
                            candidate = m.group(2).strip()
                            if len(candidate) >= 2 and candidate == candidate.upper():
                                clue_num = m.group(1)
                                answer_text = candidate
                                explanation_start = i + 1

                    # Format D: Number + CAPS answer (+ optional enum) + separator + explanation on same line
                    #   "1a ANTELOPE (8) – A charade of ANTE and LOPE"
                    #   "1a ANTELOPE – A charade of..."
                    #   "1a ANTELOPE (8): A charade of..."
                    if not clue_num:
                        m = re.match(
                            r'^(\d+[a-z]?)\s+([A-Z][A-Z\s\-\'/]+?)(?:\s*\([0-9,.\s\-]+\))?\s*[-–—:;]\s*(.+)$',
                            line
                        )
                        if m:
                            candidate = m.group(2).strip()
                            if len(candidate) >= 2 and candidate == candidate.upper():
                                clue_num = m.group(1)
                                answer_text = candidate
                                first_expl = m.group(3).strip()
                                # Collect remaining explanation lines after this one
                                more_buf, j = _collect_explanation(i + 1)
                                hint_buffer = ([first_expl] if len(first_expl) > 5 else []) + more_buf
                                clean_num = re.match(r'^(\d+)', clue_num).group(1)
                                _store_clue(clean_num, answer_text, hint_buffer, fmt_label='D')
                                i = j
                                continue

                    # Format E: "4. Clue text (6)" on one line, "ANSWER : explanation" on next
                    #   "4. Fuss follows Kipling novel about Japanese emperor (6)"
                    #   "MIKADO : ADO(fuss/commotion) placed after..."
                    if not clue_num:
                        m = re.match(r'^(\d+)\.\s+.+', line)
                        if m and i + 1 < len(lines):
                            next_line = lines[i + 1]
                            # Match "ANSWER : explanation" or "ANSWER – explanation"
                            m_ans = re.match(
                                r'^([A-Z][A-Z\s\-\'/]+?)\s*[:–—-]\s*(.+)$',
                                next_line
                            )
                            if m_ans:
                                candidate = m_ans.group(1).strip()
                                if len(candidate) >= 2 and candidate == candidate.upper():
                                    clue_num = m.group(1)
                                    answer_text = candidate
                                    first_expl = m_ans.group(2).strip()
                                    # Collect remaining explanation lines
                                    more_buf, j = _collect_explanation(i + 2)
                                    hint_buffer = ([first_expl] if len(first_expl) > 5 else []) + more_buf
                                    _store_clue(clue_num, answer_text, hint_buffer, fmt_label='E')
                                    i = j
                                    continue

                    if clue_num and answer_text and explanation_start is not None:
                        # Strip direction suffix from clue number (e.g. "1a" -> "1")
                        clean_num = re.match(r'^(\d+)', clue_num).group(1)
                        hint_buffer, j = _collect_explanation(explanation_start)
                        _store_clue(clean_num, answer_text, hint_buffer)
                        i = j
                        continue

                    i += 1
                
                print(f"✓ Extracted hints for {len(hints_map)} clues")
                return hints_map
                
            except requests.exceptions.Timeout:
                print(f"⏱️ Timeout fetching hints (attempt {attempt + 1}/3)")
                if attempt < 2:
                    time.sleep(3)
            except Exception as e:
                print(f"Error fetching hints: {e}")
                import traceback
                traceback.print_exc()
                if attempt < 2:
                    time.sleep(3)
        
        return {}


class PuzzleScraper:
    """Main scraper combining all sources"""

    def __init__(self):
        self.guardian = GuardianScraper()
        self.fifteensquared = FifteensquaredScraper()
        self.hint_generator = EnhancedHintGenerator()
        self.style_detector = AuthorStyleDetector()
        self.current_url = ''
        self.detected_author = 'generic'

    def scrape_puzzle(self, puzzle_number: str, puzzle_type: str = 'cryptic') -> Dict:
        """Scrape a puzzle from Guardian and generate hints

        Args:
            puzzle_number: The puzzle number to scrape
            puzzle_type: 'cryptic' or 'quiptic'
        """
        type_label = 'Quiptic' if puzzle_type == 'quiptic' else 'Cryptic'
        print(f"\n{'='*60}")
        print(f"Scraping Guardian {type_label} #{puzzle_number}")
        print(f"{'='*60}\n")

        # Reset API usage counters for this import
        self.hint_generator.reset_usage_stats()

        # Step 1: Guardian
        puzzle_data = self.guardian.fetch_puzzle(puzzle_number, puzzle_type)
        if 'error' in puzzle_data:
            return puzzle_data

        # Step 2: Fifteensquared
        print("\nSearching for hints on fifteensquared.net...")
        post_url = self.fifteensquared.find_puzzle_post(puzzle_number, puzzle_type)
        
        hints_map = {}
        if post_url:
            self.current_url = post_url

            # Fetch the page once, use for both author detection and hint parsing
            page_content = ''
            try:
                response = self.fifteensquared.session.get(post_url, timeout=60)
                page_content = response.text
            except Exception as e:
                print(f"⚠️  Failed to fetch fifteensquared page: {e}")

            hints_map = self.fifteensquared.fetch_hints(
                post_url, prefetched_content=page_content or None)

            # Detect author style
            self.detected_author = self.style_detector.detect_author(post_url, page_content)
            print(f"   Detected author style: {self.detected_author}")
        else:
            print("⚠️  No hints available - will import with blank hints")
        
        # Step 3: Match hints
        print("\nProcessing hints...")
        for clue in puzzle_data['clues']:
            clue_id = f"{clue['clue_number']}-{clue['direction']}"
            
            if clue_id in hints_map:
                hint_data = hints_map[clue_id]
                
                # Handle both old format (list) and new format (dict)
                if isinstance(hint_data, dict):
                    hint_paragraphs = hint_data['text']
                    definitions = hint_data.get('definitions', [])
                else:
                    hint_paragraphs = hint_data
                    definitions = []
                
                # Generate hints using detected author style, passing all available context
                clue['hints'] = self.hint_generator.generate_hints(
                    hint_paragraphs,
                    self.detected_author,
                    definitions=definitions,
                    clue_text=clue.get('clue_text'),
                    answer=clue.get('answer'),
                    puzzle_type=puzzle_type
                )
                
                # Debug: Check first clue
                if clue['clue_number'] == '1' and clue['direction'] == 'across':
                    print(f"\n   DEBUG - First clue:")
                    print(f"   Definitions found: {definitions}")
                    print(f"   Generated hints:")
                    for i, h in enumerate(clue['hints'], 1):
                        print(f"   Hint {i}: {h[:100] if h else '[EMPTY]'}")
            else:
                # No fifteensquared data for this clue - try Claude with just clue text + answer
                print(f"   No fifteensquared match for {clue_id} - trying Claude with clue text only")
                clue['hints'] = self.hint_generator.generate_hints(
                    [],
                    self.detected_author,
                    definitions=[],
                    clue_text=clue.get('clue_text'),
                    answer=clue.get('answer'),
                    puzzle_type=puzzle_type
                )
        
        clues_with_hints = len([c for c in puzzle_data['clues'] if any(c['hints'])])
        print(f"\n✓ Complete! {clues_with_hints}/{len(puzzle_data['clues'])} clues have hints")
        
        # Step 4: Build grid
        print("\nBuilding crossword grid...")
        try:
            grid_builder = GridBuilder(puzzle_data)
            puzzle_data['grid'] = grid_builder.build_and_export()
            print(f"✓ Grid built: {puzzle_data['grid']['size']}x{puzzle_data['grid']['size']}")
        except Exception as e:
            print(f"⚠️  Grid building failed: {e}")
            puzzle_data['grid'] = None

        # Attach API usage stats
        usage = self.hint_generator.get_usage_stats()
        puzzle_data['api_usage'] = usage
        if usage['api_calls'] > 0:
            print(f"\n📊 API Usage: {usage['api_calls']} calls, "
                  f"{usage['total_tokens']} tokens, "
                  f"~${usage['estimated_cost_usd']:.4f}")

        return puzzle_data
