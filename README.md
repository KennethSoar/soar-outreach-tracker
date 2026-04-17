# SOAR Outreach Tracker

Nora's pipeline view. Paste an email reply or meeting note → Claude extracts the status update → `pipeline.csv` committed back to this repo. No database. The CSV is the record, Git-backed like the rest of the FATMA vault. Part of SOAR's 90-day fleet pipeline (EPIC-FLEET-PIPELINE, story S-25).

## Secrets required in Streamlit Cloud

| Secret | Value |
|--------|-------|
| `ANTHROPIC_API_KEY` | Claude API key |
| `GITHUB_TOKEN` | KennethSoar PAT with `repo` scope (read + write — needed to commit pipeline updates) |
| `OUTREACH_TRACKER_PASSWORD` | Auth gate password for Nora / Paul |

## State file

`pipeline.csv` in this repo is the live pipeline. Every status update is a git commit.
Direct edits via GitHub UI also work — the app reads fresh on each load.

## Source

- Sparta: `tools/outreach_tracker_app.py`
- CZ: `ClaudeFiles/User/CZ/EPIC-FLEET-PIPELINE.md` — S-25
