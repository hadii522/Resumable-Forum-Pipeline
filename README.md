# Resumable Forum Data Pipeline

Collect forum threads into text files with persisted thread/board checkpoints, concurrent workers and retry-aware HTTP access. Originally developed for phpBB-style forums; released with configurable source URLs and no user sessions or scraped records.

## Workflow

`configuration → board discovery → thread pagination → cleaned text → atomic progress checkpoint`

The collector skips completed threads across restarts. A failed page cannot mark a partial thread as complete, and a failed thread prevents its board being marked complete. Requests stay on the configured host and respect its robots policy. Missing/unreadable robots policy fails closed. Browser-cookie loading and access-protection workarounds are excluded.

## Run locally

Requires Python 3.12+. From the repository root:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pytest -q
```

On macOS/Linux activate with `source .venv/bin/activate`.

```powershell
Copy-Item config.example.txt config.txt
# Edit BASE_URL and INDEX_URL for a source you are authorized to collect.
python forum_pipeline.py --config config.txt
```

Data comes from the configured forum's public HTML. Output stays in `output_posts/`, and checkpoints in `state/`. Both are local and ignored by Git. No database or paid service is needed. Keep configuration, session material and collected personal records out of commits.

## Verification and limits

Ten offline tests exercise checkpoint recovery, a failed second page, successful thread output, board completion and access-policy enforcement. Fixtures are authored examples, not copied forum posts. Tests make no live forum calls. Current external-site markup and large-scale throughput have not been verified. Unicode text is retained; decorative-line filtering remains a documented heuristic. Run one collector process per state directory; this release does not implement multi-process leases.

See [the engineering log](docs/ENGINEERING_LOG.md) for fixes. Author: Aizaz Haider Goraya.

## Discovery-state upgrade

A failed discovery page retains its resume checkpoint and cannot populate a completed cache or mark a board complete. Old board-completion flags and unversioned thread-list caches are invalidated on upgrade; completed individual-thread checkpoints are retained. State and cache paths are ignored by Git.
