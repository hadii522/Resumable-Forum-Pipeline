#!/usr/bin/env python3
"""
Chicken Smoothie Forum Scraper - Improved Version
A robust web scraper for extracting posts from Chicken Smoothie forums with enhanced error handling and features.
"""

import requests
from bs4 import BeautifulSoup, Tag
import os
import time
import threading
import json
import logging
from urllib.parse import urljoin, urlparse
import re
from random import uniform
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from datetime import datetime
from typing import List, Set, Dict, Optional
import concurrent.futures


# 🌐 Configuration
class DiscoveryIncomplete(RuntimeError):
    """Discovery failed before the board could be fully enumerated."""


class Config:
    def __init__(self, config_file="config.txt"):
        self.config_file = config_file
        self._load_config()

    def _load_config(self):
        """Load configuration from file."""
        config = {}
        try:
            with open(self.config_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, value = line.split("=", 1)
                        config[key.strip()] = value.strip()
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Config file '{self.config_file}' not found. Please create this file with your settings."
            )
        except Exception as e:
            raise Exception(f"Error loading config file '{self.config_file}': {e}")

        # Set configuration values
        self.BASE_URL = config.get("BASE_URL")
        if not self.BASE_URL:
            raise ValueError("BASE_URL is required in config file")

        self.INDEX_URL = config.get("INDEX_URL")
        if not self.INDEX_URL:
            self.INDEX_URL = urljoin(self.BASE_URL, "index.php")

        # HTTP Headers
        self.HEADERS = {
            "User-Agent": config.get(
                "USER_AGENT",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            ),
            "Accept": config.get(
                "ACCEPT",
                "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            ),
            "Accept-Language": config.get("ACCEPT_LANGUAGE", "en-US,en;q=0.5"),
            "Accept-Encoding": config.get("ACCEPT_ENCODING", "gzip, deflate"),
            "Connection": config.get("CONNECTION", "keep-alive"),
            "Upgrade-Insecure-Requests": config.get("UPGRADE_INSECURE_REQUESTS", "1"),
        }

        # Scraping settings
        self.MAX_THREADS = int(config.get("MAX_THREADS", "5"))
        self.REQUEST_TIMEOUT = int(config.get("REQUEST_TIMEOUT", "15"))
        self.MIN_DELAY = float(config.get("MIN_DELAY", "1.0"))
        self.MAX_DELAY = float(config.get("MAX_DELAY", "3.0"))
        self.MAX_RETRIES = int(config.get("MAX_RETRIES", "5"))
        self.BACKOFF_FACTOR = float(config.get("BACKOFF_FACTOR", "0.5"))

        # Output settings
        self.OUTPUT_DIR = config.get("OUTPUT_DIR", "output_posts")
        self.PROGRESS_FILE = config.get("PROGRESS_FILE", "progress.json")
        self.LOG_FILE = config.get("LOG_FILE", "scraper.log")
        self.LEAF_BOARDS_CACHE_FILE = config.get(
            "LEAF_BOARDS_CACHE_FILE", "leaf_boards_cache.json"
        )
        self.THREAD_LISTS_CACHE_FILE = config.get(
            "THREAD_LISTS_CACHE_FILE", "thread_lists_cache.json"
        )
        self.CACHE_EXPIRY_DAYS = int(config.get("CACHE_EXPIRY_DAYS", "7"))

        # Content filtering
        self.MIN_POST_LENGTH = int(config.get("MIN_POST_LENGTH", "10"))
        self.EXCLUDE_QUOTES = config.get("EXCLUDE_QUOTES", "true").lower() == "true"
        self.INCLUDE_METADATA = config.get("INCLUDE_METADATA", "true").lower() == "true"


# 📝 Setup logging
def setup_logging(config):
    """Configure logging with both file and console output."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler(config.LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    return logging.getLogger(__name__)


# Create global config instance
logger = logging.getLogger(__name__)


# 📁 File management
class FileManager:
    def __init__(self, config):
        self.config = config
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        self.progress_lock = threading.RLock()
        self.scraped_threads = self.load_progress()

    def load_progress(self) -> Dict[str, bool]:
        """Load progress from file."""
        if os.path.exists(self.config.PROGRESS_FILE):
            try:
                with open(self.config.PROGRESS_FILE, "r", encoding="utf-8") as f:
                    records = json.load(f)
                    if records.get("_schema_version") != 2:
                        records = {
                            key: value
                            for key, value in records.items()
                            if key.startswith("thread_")
                        }
                    records["_schema_version"] = 2
                    return records
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Failed to load progress file: {e}")
        return {"_schema_version": 2}

    def save_progress(self):
        """Atomically persist checkpoints; propagate disk errors rather than losing state."""
        from pathlib import Path

        with self.progress_lock:
            target = Path(self.config.PROGRESS_FILE)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(
                json.dumps(self.scraped_threads, indent=2), encoding="utf-8"
            )
            temporary.replace(target)

    def mark_thread_completed(self, thread_id: str):
        """Mark a thread as completed."""
        with self.progress_lock:
            self.scraped_threads[f"thread_{thread_id}"] = True
        self.save_progress()

    def is_thread_completed(self, thread_id: str) -> bool:
        """Check if a thread has been completed."""
        return self.scraped_threads.get(f"thread_{thread_id}", False)

    def mark_board_completed(self, board_id: str):
        """Mark a board as completed."""
        with self.progress_lock:
            self.scraped_threads[f"board_{board_id}"] = True
        self.save_progress()

    def is_board_completed(self, board_id: str) -> bool:
        """Check if a board has been completed."""
        return self.scraped_threads.get(f"board_{board_id}", False)


# 🌐 HTTP client with retry logic
class HTTPClient:
    def __init__(self, config):
        self.config = config
        self.session = self._create_session()
        self._robots = None

    def _create_session(self) -> requests.Session:
        """Create a session with retry logic."""
        session = requests.Session()
        retry = Retry(
            total=self.config.MAX_RETRIES,
            read=self.config.MAX_RETRIES,
            connect=self.config.MAX_RETRIES,
            backoff_factor=self.config.BACKOFF_FACTOR,
            status_forcelist=(500, 502, 503, 504, 429),
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session

    def get(self, url: str, **kwargs) -> Optional[requests.Response]:
        """Make a GET request with error handling."""
        try:
            from urllib.robotparser import RobotFileParser

            if urlparse(url).netloc != urlparse(self.config.BASE_URL).netloc:
                logger.error("Refusing a URL outside the configured source")
                return None
            if self._robots is None:
                robots_url = urljoin(self.config.BASE_URL, "/robots.txt")
                robots_response = self.session.get(
                    robots_url, timeout=self.config.REQUEST_TIMEOUT
                )
                robots_response.raise_for_status()
                self._robots = RobotFileParser()
                self._robots.parse(robots_response.text.splitlines())
            if not self._robots.can_fetch(self.config.HEADERS["User-Agent"], url):
                logger.warning("Source robots policy disallows this URL")
                return None
            response = self.session.get(
                url,
                headers=self.config.HEADERS,
                timeout=self.config.REQUEST_TIMEOUT,
                **kwargs,
            )
            response.raise_for_status()

            # Check if we got an Anubis protection page
            if "Making sure you're not a bot" in response.text:
                logger.warning(
                    "Detected Anubis protection page - this request was blocked"
                )
                logger.warning(
                    "Collection stopped: source access restrictions must be respected"
                )
                return None

            return response
        except requests.exceptions.RequestException as e:
            logger.error(f"Request failed for {url}: {e}")
            return None


# 🔍 URL utilities
class URLUtils:
    def __init__(self, config):
        self.config = config

    def extract_thread_id(self, thread_url: str) -> Optional[str]:
        """Extract thread ID from URL."""
        match = re.search(r"t=(\d+)", thread_url)
        return match.group(1) if match else None

    def extract_board_id(self, board_url: str) -> Optional[str]:
        """Extract board ID from URL."""
        match = re.search(r"f=(\d+)", board_url)
        return match.group(1) if match else None

    def clean_url(self, url: str) -> str:
        """Clean and normalize URL."""
        return urljoin(self.config.BASE_URL, url.replace("./", "").strip())

    def normalize_thread_url(self, url: str) -> str:
        """Return canonical thread URL (strip p=, hilit=, and fragments)."""
        from urllib.parse import urlparse, parse_qs, urlunparse, urlencode

        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        # Only keep 'f' and 't'
        keep = {k: v for k, v in qs.items() if k in ("f", "t")}
        new_query = urlencode(keep, doseq=True)
        return urlunparse(parsed._replace(query=new_query, fragment=""))


# 📊 Content parser
class ContentParser:
    def __init__(self, config):
        self.config = config

    def clean_post_text(self, post_element) -> str:
        """Clean and extract only the main post text, removing decorations, images, emojis, and non-content lines."""
        # Remove quotes if configured
        if self.config.EXCLUDE_QUOTES:
            for quote in post_element.find_all("div", class_="quotecontent"):
                quote.decompose()

        # Replace <br> tags with newlines
        for br in post_element.find_all("br"):
            br.replace_with("\n")

        # Get text content
        text = post_element.get_text(separator="\n")

        # Split into lines and clean
        lines = text.splitlines()
        cleaned_lines = []
        for line in lines:
            line = line.strip()
            # Remove empty lines
            if not line:
                continue
            # Remove lines that are mostly non-alphanumeric (decorative)
            alnum_ratio = sum(c.isalnum() for c in line) / max(len(line), 1)
            if alnum_ratio < 0.3:
                continue
            cleaned_lines.append(line)

        # Join cleaned lines
        cleaned_text = "\n".join(cleaned_lines).strip()

        # Filter out very short posts
        if len(cleaned_text) < self.config.MIN_POST_LENGTH:
            return ""

        return cleaned_text

    def extract_post_metadata(self, post_element) -> Dict[str, str]:
        """Extract metadata from a post (author, date, etc.)."""
        metadata = {}

        # Try to find author
        author_elem = post_element.find_previous_sibling("div", class_="author")
        if author_elem:
            author_link = author_elem.find("a")
            if author_link:
                metadata["author"] = author_link.get_text(strip=True)

        # Try to find date
        date_elem = post_element.find_previous_sibling("div", class_="date")
        if date_elem:
            metadata["date"] = date_elem.get_text(strip=True)

        return metadata


# 🧵 Thread scraper
class ThreadScraper:
    def __init__(self, file_manager: FileManager, http_client: HTTPClient, config):
        self.file_manager = file_manager
        self.http_client = http_client
        self.config = config
        self.parser = ContentParser(config)
        self.url_utils = URLUtils(config)

    def scrape_thread(self, thread_url: str, board_id: Optional[str] = None) -> bool:
        """Scrape a single thread."""
        thread_url = self.url_utils.normalize_thread_url(thread_url)
        thread_id = self.url_utils.extract_thread_id(thread_url)
        if not thread_id:
            logger.error(f"Could not extract thread ID from {thread_url}")
            return False

        # Check if already scraped
        if self.file_manager.is_thread_completed(thread_id):
            return True

        # Create board-specific directory
        if board_id:
            board_dir = os.path.join(self.config.OUTPUT_DIR, f"board_{board_id}")
            os.makedirs(board_dir, exist_ok=True)
            filename = os.path.join(board_dir, f"post_{thread_id}.txt")
        else:
            filename = os.path.join(self.config.OUTPUT_DIR, f"post_{thread_id}.txt")

        start = 0
        total_posts = 0
        posts_content = []  # Store posts in memory first

        try:
            while True:
                paged_url = f"{thread_url}&start={start}"
                response = self.http_client.get(paged_url)

                if not response:
                    logger.error(f"Failed to fetch page for thread {thread_id}")
                    return False

                soup = BeautifulSoup(response.text, "html.parser")
                posts = soup.find_all("div", class_="postbody")

                if not posts:
                    logger.warning(
                        f"No posts found on page {start} for thread {thread_id}"
                    )
                    return False

                valid_posts = 0
                for post in posts:
                    text = self.parser.clean_post_text(post)
                    if not text:
                        continue  # Skip posts with no valid content

                    post_content = ""
                    if self.config.INCLUDE_METADATA:
                        metadata = self.parser.extract_post_metadata(post)
                        if metadata:
                            post_content += f"[METADATA] {json.dumps(metadata)}\n"
                    post_content += text + "\n" + "=" * 50 + "end" + "=" * 50 + "\n"

                    posts_content.append(post_content)
                    total_posts += 1
                    valid_posts += 1

                if valid_posts == 0:
                    logger.info(
                        f"No valid posts found on page {start}, ending thread {thread_id}"
                    )
                    pass

                # Check pagination
                if not self._has_next_page(soup, start):
                    break

                start += 10
                time.sleep(uniform(self.config.MIN_DELAY, self.config.MAX_DELAY))

            # Only create file if we have actual posts
            if total_posts > 0:
                with open(filename, "w", encoding="utf-8") as f:
                    f.writelines(posts_content)
                logger.info(f"Completed thread {thread_id} with {total_posts} posts")
                self.file_manager.mark_thread_completed(thread_id)
                return True
            else:
                return False

        except Exception as e:
            logger.error(f"Error scraping thread {thread_id}: {e}")
            return False

    def _has_next_page(self, soup: BeautifulSoup, current_start: int) -> bool:
        """Check if there's a next page."""
        pagination = soup.find("div", class_="pagination")
        if not pagination:
            return False

        page_info_link = pagination.find("a", onclick=re.compile("jumpto"))
        if page_info_link:
            strong_tags = page_info_link.find_all("strong")
            if len(strong_tags) >= 2:
                try:
                    current_page = int(strong_tags[0].text)
                    total_pages = int(strong_tags[1].text)
                    return current_page < total_pages
                except ValueError:
                    pass

        return False


# 📋 Board scraper
class BoardScraper:
    def __init__(self, file_manager: FileManager, http_client: HTTPClient, config):
        self.file_manager = file_manager
        self.http_client = http_client
        self.config = config
        self.url_utils = URLUtils(config)

    def find_leaf_boards(
        self, board_url: str, visited: Optional[Set[str]] = None, is_index: bool = False
    ) -> List[str]:
        if visited is None:
            visited = set()
        if board_url in visited:
            return []
        visited.add(board_url)
        response = self.http_client.get(board_url)
        if not response:
            logger.error(f"Failed to load board page {board_url}")
            return []
        soup = BeautifulSoup(response.text, "html.parser")
        # Special case: if this is the index page, collect all board links and recurse
        if is_index:
            board_links = set()
            for a in soup.find_all("a", href=True):
                href = str(a.get("href", ""))
                if "viewforum.php?f=" in href:
                    full_url = self.url_utils.clean_url(href)
                    board_links.add(full_url)
            leaf_boards = []
            for board_link in board_links:
                leaf_boards.extend(
                    self.find_leaf_boards(board_link, visited, is_index=False)
                )
            return leaf_boards
        # Check if board has pagination (indicates it's a thread board)
        pagination = soup.find("div", class_="pagination")
        if pagination:
            # This is a thread board, add it to the list
            return [board_url]
        # Otherwise, look for sub-board links (category board)
        sub_boards = set()
        for a in soup.find_all("a", href=True):
            href = str(a.get("href", ""))
            if "viewforum.php?f=" in href:
                full_url = self.url_utils.clean_url(href)
                if full_url != board_url:
                    sub_boards.add(full_url)
        leaf_boards = []
        for sub_board_url in sub_boards:
            leaf_boards.extend(
                self.find_leaf_boards(sub_board_url, visited, is_index=False)
            )
        return leaf_boards

    def load_leaf_boards_cache(self) -> Optional[List[str]]:
        """Load leaf boards from cache if it exists and is not expired."""
        if not os.path.exists(self.config.LEAF_BOARDS_CACHE_FILE):
            return None
        try:
            with open(self.config.LEAF_BOARDS_CACHE_FILE, "r", encoding="utf-8") as f:
                cache_data = json.load(f)
            cache_time = datetime.fromisoformat(cache_data["timestamp"])
            if (datetime.now() - cache_time).days < self.config.CACHE_EXPIRY_DAYS:
                return cache_data["boards"]
            else:
                logger.info(
                    f"Cache expired (age: {(datetime.now() - cache_time).days} days), re-discovering boards"
                )
                return None
        except (json.JSONDecodeError, IOError, KeyError) as e:
            logger.warning(f"Failed to load leaf boards cache: {e}")
            return None

    def save_leaf_boards_cache(self, boards: List[str]):
        """Save leaf boards to cache with timestamp."""
        try:
            cache_data = {"timestamp": datetime.now().isoformat(), "boards": boards}
            os.makedirs(
                os.path.dirname(os.path.abspath(self.config.LEAF_BOARDS_CACHE_FILE)),
                exist_ok=True,
            )
            with open(self.config.LEAF_BOARDS_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache_data, f, indent=2)
            logger.info(f"Saved {len(boards)} leaf boards to cache")
        except IOError as e:
            logger.error(f"Failed to save leaf boards cache: {e}")

    def load_thread_list_cache(self, board_id: str) -> Optional[Dict]:
        """Load thread list cache for a specific board."""
        if not os.path.exists(self.config.THREAD_LISTS_CACHE_FILE):
            return None
        try:
            with open(self.config.THREAD_LISTS_CACHE_FILE, "r", encoding="utf-8") as f:
                cache_data = json.load(f)
            board_cache = cache_data.get(f"board_{board_id}")
            if board_cache:
                cache_time = datetime.fromisoformat(board_cache["timestamp"])
                if (
                    board_cache.get("complete") is True
                    and (datetime.now() - cache_time).days
                    < self.config.CACHE_EXPIRY_DAYS
                ):
                    return board_cache
                else:
                    logger.info(
                        f"Thread list cache expired for board {board_id} (age: {(datetime.now() - cache_time).days} days)"
                    )
            return None
        except (json.JSONDecodeError, IOError, KeyError) as e:
            logger.warning(
                f"Failed to load thread list cache for board {board_id}: {e}"
            )
            return None

    def save_thread_list_cache(
        self, board_id: str, threads: List[str], last_page_scanned: int
    ):
        """Save thread list cache for a specific board."""
        try:
            cache_data = {}
            if os.path.exists(self.config.THREAD_LISTS_CACHE_FILE):
                with open(
                    self.config.THREAD_LISTS_CACHE_FILE, "r", encoding="utf-8"
                ) as f:
                    cache_data = json.load(f)

            cache_data[f"board_{board_id}"] = {
                "timestamp": datetime.now().isoformat(),
                "threads": threads,
                "complete": True,
                "last_page_scanned": last_page_scanned,
            }

            os.makedirs(
                os.path.dirname(os.path.abspath(self.config.THREAD_LISTS_CACHE_FILE)),
                exist_ok=True,
            )
            with open(self.config.THREAD_LISTS_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache_data, f, indent=2)
            logger.info(f"Saved {len(threads)} threads to cache for board {board_id}")
        except IOError as e:
            logger.error(f"Failed to save thread list cache for board {board_id}: {e}")

    def get_all_boards(self) -> List[str]:
        """Get all leaf board URLs (with caching)."""
        logger.info("Getting all leaf board links...")

        # Try to load from cache first
        cached_boards = self.load_leaf_boards_cache()
        if cached_boards:
            return cached_boards

        # If no cache or expired, discover boards
        logger.info("Discovering leaf boards (this may take a while)...")
        boards = self.find_leaf_boards(self.config.INDEX_URL, is_index=True)

        # Save to cache for next time
        self.save_leaf_boards_cache(boards)

        return boards

    def get_all_threads_from_board(self, board_url: str) -> List[str]:
        """Get all thread URLs from a board (with caching and resume capability)."""
        board_id = self.url_utils.extract_board_id(board_url)
        logger.info(f"Scanning board {board_id}: {board_url}")

        # Try to load from cache first
        if board_id is None:
            logger.error(f"Could not extract board ID from {board_url}")
            return []
        cached_data = self.load_thread_list_cache(board_id)
        if cached_data:
            logger.info(
                f"Using cached thread list for board {board_id} ({len(cached_data['threads'])} threads)"
            )
            return cached_data["threads"]

        # If no cache, scan from beginning (or resume from last saved position)
        thread_links = set()
        start = 0
        # Try to resume from last saved position
        resume_data = self._load_board_scan_progress(board_id)
        if resume_data:
            thread_links = set(resume_data.get("threads", []))
            start = resume_data.get("last_page", 0)
            logger.info(
                f"Resuming board {board_id} from page {start} with {len(thread_links)} existing threads"
            )

        consecutive_empty_pages = 0
        max_empty_pages = 3  # After 3 consecutive empty pages

        while True:
            paged_url = f"{board_url}&start={start}"
            response = self.http_client.get(paged_url)

            if not response:
                logger.error(f"Failed to fetch board page {start}")
                # Save progress before breaking
                self._save_board_scan_progress(board_id, list(thread_links), start)
                raise DiscoveryIncomplete(
                    f"Board {board_id} discovery paused at offset {start}"
                )

            soup = BeautifulSoup(response.text, "html.parser")
            pre_count = len(thread_links)

            for a in soup.find_all("a", href=True):
                href = str(a.get("href", ""))
                if "viewtopic.php?f=" in href and "&t=" in href:
                    full_url = self.url_utils.clean_url(href)
                    full_url = self.url_utils.normalize_thread_url(full_url)
                    thread_links.add(full_url)

            new_links = len(thread_links) - pre_count
            logger.info(f"Page {start} → {new_links} new threads")

            # Save progress after each page
            self._save_board_scan_progress(board_id, list(thread_links), start)

            if new_links == 0:
                consecutive_empty_pages += 1
                if consecutive_empty_pages >= max_empty_pages:
                    logger.info(
                        f"Stopping board {board_id} after {max_empty_pages} consecutive empty pages"
                    )
                    break
            else:
                consecutive_empty_pages = 0  # Reset counter if we found threads

            start += 25
            time.sleep(uniform(self.config.MIN_DELAY, self.config.MAX_DELAY))

        thread_list = list(thread_links)
        logger.info(f"Found {len(thread_list)} threads in board {board_id}")

        # Save to cache and clear progress file
        if board_id is not None:
            self.save_thread_list_cache(board_id, thread_list, start)
            self._clear_board_scan_progress(
                board_id
            )  # Clear progress file after successful completion

        return thread_list

    def _load_board_scan_progress(self, board_id: str) -> Optional[Dict]:
        """Load board scanning progress from file."""
        from pathlib import Path

        parent = Path(self.config.PROGRESS_FILE).parent
        parent.mkdir(parents=True, exist_ok=True)
        progress_file = str(parent / f"board_scan_progress_{board_id}.json")
        if os.path.exists(progress_file):
            try:
                with open(progress_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(
                    f"Failed to load board scan progress for {board_id}: {e}"
                )
        return None

    def _save_board_scan_progress(
        self, board_id: str, threads: List[str], last_page: int
    ):
        """Save board scanning progress to file."""
        from pathlib import Path

        parent = Path(self.config.PROGRESS_FILE).parent
        parent.mkdir(parents=True, exist_ok=True)
        progress_file = str(parent / f"board_scan_progress_{board_id}.json")
        try:
            progress_data = {
                "board_id": board_id,
                "threads": threads,
                "last_page": last_page,
                "timestamp": datetime.now().isoformat(),
            }
            with open(progress_file, "w", encoding="utf-8") as f:
                json.dump(progress_data, f, indent=2)
        except IOError as e:
            logger.warning(f"Failed to save board scan progress for {board_id}: {e}")

    def _clear_board_scan_progress(self, board_id: str):
        """Clear board scanning progress file after successful completion."""
        from pathlib import Path

        parent = Path(self.config.PROGRESS_FILE).parent
        parent.mkdir(parents=True, exist_ok=True)
        progress_file = str(parent / f"board_scan_progress_{board_id}.json")
        try:
            if os.path.exists(progress_file):
                os.remove(progress_file)
                logger.debug(f"Cleared progress file for board {board_id}")
        except IOError as e:
            logger.warning(f"Failed to clear progress file for board {board_id}: {e}")


# 🚀 Main scraper
class ForumScraper:
    def __init__(self, config, max_threads: Optional[int] = None):
        self.config = config
        self.file_manager = FileManager(config)
        self.http_client = HTTPClient(config)
        self.thread_scraper = ThreadScraper(self.file_manager, self.http_client, config)
        self.board_scraper = BoardScraper(self.file_manager, self.http_client, config)
        self.url_utils = URLUtils(config)
        self.max_threads = max_threads or config.MAX_THREADS

    def scrape_forum(self):
        """Main scraping function."""
        logger.info("Starting Chicken Smoothie forum scraper...")

        all_boards = self.board_scraper.get_all_boards()
        logger.info(f"Total leaf boards to scrape: {len(all_boards)}")
        if not all_boards:
            logger.error("No boards found to scrape")
            return

        for board_url in all_boards:
            try:
                board_id = self.url_utils.extract_board_id(board_url)
                if board_id is None:
                    logger.error(
                        f"Could not extract board ID from {board_url}, skipping."
                    )
                    continue
                if self.file_manager.is_board_completed(board_id):
                    logger.info(f"Board {board_id} already completed, skipping.")
                    continue
                thread_urls = self.board_scraper.get_all_threads_from_board(board_url)
                logger.info(
                    f"Scraping {len(thread_urls)} threads from board {board_id}"
                )

                completed = True
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=self.max_threads
                ) as executor:
                    future_to_thread = {
                        executor.submit(
                            self.thread_scraper.scrape_thread, thread_url, board_id
                        ): thread_url
                        for thread_url in thread_urls
                    }
                    for future in concurrent.futures.as_completed(future_to_thread):
                        thread_url = future_to_thread[future]
                        try:
                            result = future.result(timeout=60)
                            completed = completed and bool(result)
                        except Exception as exc:
                            completed = False
                            logger.error(
                                f"Thread scraping failed for {thread_url}: {exc}"
                            )

                # Mark board as completed
                if completed and thread_urls:
                    self.file_manager.mark_board_completed(board_id)

            except Exception as e:
                logger.error(f"Error processing board {board_url}: {e}")

            # Delay between boards
            time.sleep(uniform(3.5, 5.0))

        logger.info("🎉Finished scraping all boards!")


# 🎯 Main execution
def main():
    import argparse

    parser = argparse.ArgumentParser(description="Resumable forum collection")
    parser.add_argument("--config", default="config.txt")
    args = parser.parse_args()
    config = Config(args.config)
    setup_logging(config)
    scraper = ForumScraper(config)
    scraper.scrape_forum()


if __name__ == "__main__":
    main()
