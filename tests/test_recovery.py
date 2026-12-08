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
