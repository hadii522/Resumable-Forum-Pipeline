from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

import pytest
import forum_pipeline as f


def config(tmp_path):
    return SimpleNamespace(
        OUTPUT_DIR=str(tmp_path / "output"),
        PROGRESS_FILE=str(tmp_path / "state/progress.json"),
        BASE_URL="https://example.org/forum/",
        INDEX_URL="https://example.org/forum/index.php",
        INCLUDE_METADATA=False,
        EXCLUDE_QUOTES=True,
        MIN_POST_LENGTH=5,
        MIN_DELAY=0,
        MAX_DELAY=0,
        MAX_THREADS=1,
    )


def response(html):
    return SimpleNamespace(text=html)


POST = '<div class="postbody">A sufficiently detailed example forum post.</div>'


def test_checkpoint_survives_restart(tmp_path):
    cfg = config(tmp_path)
    manager = f.FileManager(cfg)
    manager.mark_thread_completed("42")
    assert f.FileManager(cfg).is_thread_completed("42")


def test_new_board_completion_remains_valid_across_restart(tmp_path):
    cfg = config(tmp_path)
    manager = f.FileManager(cfg)
    manager.mark_board_completed("1")
    assert f.FileManager(cfg).is_board_completed("1")


def test_unicode_posts_are_not_silently_dropped(tmp_path):
    from bs4 import BeautifulSoup

    text = "یہ ایک مکمل فورم پیغام ہے جسے محفوظ رکھنا چاہیے"
    post = BeautifulSoup("<div>" + text + "</div>", "html.parser").div
    assert text in f.ContentParser(config(tmp_path)).clean_post_text(post)


def test_partial_pagination_failure_is_not_completed(tmp_path):
    cfg = config(tmp_path)
    manager = f.FileManager(cfg)
    http = Mock()
    http.get.side_effect = [response(POST), None]
    scraper = f.ThreadScraper(manager, http, cfg)
    with (
        patch.object(scraper, "_has_next_page", return_value=True),
        patch("forum_pipeline.time.sleep"),
    ):
        assert not scraper.scrape_thread(
            "https://example.org/forum/viewtopic.php?t=42", "1"
        )
    assert not f.FileManager(cfg).is_thread_completed("42")
    assert not list(Path(cfg.OUTPUT_DIR).rglob("post_*.txt"))


def test_successful_thread_is_written_and_not_fetched_again(tmp_path):
    cfg = config(tmp_path)
    manager = f.FileManager(cfg)
    http = Mock()
    http.get.return_value = response(POST)
    scraper = f.ThreadScraper(manager, http, cfg)
    with patch.object(scraper, "_has_next_page", return_value=False):
        assert scraper.scrape_thread(
            "https://example.org/forum/viewtopic.php?t=42", "1"
        )
        assert scraper.scrape_thread(
            "https://example.org/forum/viewtopic.php?t=42", "1"
        )
    assert http.get.call_count == 1
    assert len(list(Path(cfg.OUTPUT_DIR).rglob("post_42.txt"))) == 1


@pytest.mark.parametrize("success", [True, False])
def test_failed_thread_prevents_board_completion(tmp_path, success):
    cfg = config(tmp_path)
    with patch("forum_pipeline.HTTPClient"):
        scraper = f.ForumScraper(cfg)
    scraper.board_scraper = Mock()
    scraper.board_scraper.get_all_boards.return_value = [
        "https://example.org/forum/viewforum.php?f=1"
    ]
    scraper.board_scraper.get_all_threads_from_board.return_value = [
        "https://example.org/forum/viewtopic.php?t=42"
    ]
    scraper.thread_scraper = Mock()
    scraper.thread_scraper.scrape_thread.return_value = success
    with patch("forum_pipeline.time.sleep"):
        scraper.scrape_forum()
    assert scraper.file_manager.is_board_completed("1") is success


def test_disallowed_robots_and_other_host_make_no_content_request():
    cfg = SimpleNamespace(
        BASE_URL="https://example.org/",
        REQUEST_TIMEOUT=1,
        HEADERS={"User-Agent": "Collector"},
    )
    client = f.HTTPClient.__new__(f.HTTPClient)
    client.config = cfg
    client._robots = Mock()
    client._robots.can_fetch.return_value = False
    client.session = Mock()
    assert client.get("https://example.org/private") is None
    assert client.get("https://other.example.org/page") is None
    client.session.get.assert_not_called()


def test_failed_board_discovery_retains_resume_and_never_completes(tmp_path):
    cfg = config(tmp_path)
    cfg.THREAD_LISTS_CACHE_FILE = str(tmp_path / "threads.json")
    cfg.LEAF_BOARDS_CACHE_FILE = str(tmp_path / "boards.json")
    cfg.CACHE_EXPIRY_DAYS = 7
    with patch("forum_pipeline.HTTPClient"):
        pipeline = f.ForumScraper(cfg)
    pipeline.board_scraper.get_all_boards = Mock(
        return_value=["https://example.org/forum/viewforum.php?f=1"]
    )
    pipeline.board_scraper.http_client.get = Mock(
        side_effect=[response('<a href="viewtopic.php?f=1&t=42">Thread</a>'), None]
    )
    pipeline.thread_scraper.scrape_thread = Mock(return_value=True)
    with patch("forum_pipeline.time.sleep"):
        pipeline.scrape_forum()
    assert not pipeline.file_manager.is_board_completed("1")
    assert (Path(cfg.PROGRESS_FILE).parent / "board_scan_progress_1.json").exists()
    assert not Path(cfg.THREAD_LISTS_CACHE_FILE).exists()
    pipeline.thread_scraper.scrape_thread.assert_not_called()


def test_legacy_board_checkpoints_are_invalidated_but_threads_retained(tmp_path):
    import json

    cfg = config(tmp_path)
    Path(cfg.PROGRESS_FILE).parent.mkdir(parents=True)
    Path(cfg.PROGRESS_FILE).write_text(json.dumps({"board_1": True, "thread_42": True}))
    manager = f.FileManager(cfg)
    assert manager.is_thread_completed("42")
    assert not manager.is_board_completed("1")
