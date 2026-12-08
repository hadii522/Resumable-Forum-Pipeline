# Engineering log

Release review: 9 December 2026. Original project folders are preserved.

| Problem | Fix | Verification |
| --- | --- | --- |
| Machine-specific config path and import-time file access | Relative configuration, explicit --config CLI and no import-time config loading | CLI help and configuration-free import |
| Partial pages and failed threads could be recorded complete | Incomplete pagination returns failure; board checkpoint requires every thread to succeed | Partial-page and failed-board recovery tests |
| Checkpoint overwrite could truncate the only state file | Write to a temporary file and atomically replace the checkpoint | Checkpoint reload test |
| Implicit browser-session loading mixed private state into collection | Removed cookie loading; enforce configured host and robots policy | Host/robots tests and source review |
