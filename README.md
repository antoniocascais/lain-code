# lain-code

Analytics dashboard for [Claude Code](https://docs.anthropic.com/en/docs/claude-code) and [Mistral Vibe](https://docs.mistral.ai/mistral-vibe) sessions.

Parses conversation logs from `~/.claude/projects/` (Claude Code JSONL) and `~/.vibe/logs/session/unified/` (Vibe session metadata) and serves a web UI with:

- **Source filtering** — All sources / Claude / Vibe filter (defaults to All), with source badges on projects and a Source column in the sessions table
- **Model usage breakdown** — doughnut chart showing distribution across Opus, Sonnet, Haiku, Mistral models
- **Token stats** — input, output, cache read, cache create per session
- **Cost estimation** — estimated API value based on Anthropic and Mistral pricing (not actual spend)
- **Project filtering** — sidebar with search, select/deselect all
- **Date range filtering** — presets (today, 7d, 30d) or custom range
- **Sortable sessions table** — all metrics per session

CRT aesthetic inspired by Serial Experiments Lain, with dark and light themes.

![Dark theme](https://github.com/user-attachments/assets/f04156ab-2afb-49a5-93bc-069c25ced1a1)
![Light theme](https://github.com/user-attachments/assets/4f29b658-9676-4131-8d96-8dd054389666)

## Quick start

```bash
make build
make serve
```

Open http://localhost:8000

## Requirements

- Docker + Docker Compose
- `~/.claude/projects/` directory (created by Claude Code)
- `~/.vibe/logs/session/unified/` directory (created by Mistral Vibe) — optional; the dashboard works with either data root alone

Everything runs locally — no telemetry, no session data leaves your machine. The frontend loads Google Fonts and Chart.js from CDN (standard browser requests, no app data sent).

## How it works

The app runs in a Docker container with both data roots mounted read-only: `~/.claude/projects/` at `/data` (`LAIN_DATA_DIR=/data`) and the Vibe root at `/vibe-data` (`LAIN_VIBE_DATA_DIR=/vibe-data`, host path overridable via `VIBE_DATA_DIR`, default `~/.vibe/logs/session/unified`) — see `docker-compose.yml`. A FastAPI backend scans the session files and serves both the API and the static frontend.

## Data sources

| | Claude Code | Mistral Vibe |
|---|---|---|
| Env var | `LAIN_DATA_DIR` | `LAIN_VIBE_DATA_DIR` |
| Default root | `~/.claude/projects` | `~/.vibe/logs/session/unified` |
| Layout | `<project>/<session>.jsonl` | `<session-id>/listing-summary.json`, `CURRENT`, optional `meta.json`, `journal/*.jsonl`, `chunks/`, `generations/`, `tool-results/`; child agents may appear as `child-<id>` directories |
| Stats source | JSONL assistant messages | Validated listing usage, falling back to saved `meta.json` usage |

**Source filtering.** `GET /api/projects` and `GET /api/stats` accept `source=all|claude|vibe` (API default `claude` for backward compatibility; the UI always sends it explicitly and defaults to All). `GET /api/session/events` accepts `source=claude|vibe` plus `file`, resolved against the selected root with traversal protection. Every session in `sessions_list` carries `source=claude|vibe`; Vibe project keys are prefixed `vibe-` (hash of the working directory) and project names use the working directory in `meta.json` or the listing.

**Refresh and caching.** The server caches up to 4,096 Claude session summaries and 4,096 working-directory lookups per process. Changes to file identity, size or timestamps invalidate a cached entry. Transient stats and session-event failures retain the previous display and retry with exponential backoff up to 30 seconds. A longer HTTP `Retry-After` takes precedence.

**Vibe session usage.** Each directory contributes one cumulative measurement. The reader validates the listing identity, the digest of `CURRENT` and the active journal’s path, size and modification time. It never reads journal contents for stats. For five seconds after the same journal grows, the dashboard shows provisional usage and retries while the tab is visible and no rows are selected. Persistent mismatches, truncation and invalid listings fall back to saved metadata with a warning. A session without usable usage is skipped. The API exposes the selected file in `usage_source`.

**Child sessions.** Vibe accounts for subagents separately. A verified `child-*` listing contributes tokens even when the child has no `meta.json`. Its parent and root IDs are available on the session. For a verified child without a recorded model, the dashboard estimates cost at the root session’s rates, even if the root is outside the filter. The API keeps `model=null`, sets `pricing_model` and `pricing_fallback=true`, and reports the estimated subtotal in `pricing_fallback_cost`. A missing or unpriced root leaves the child unpriced. Older children with only `meta.json` retain an overlap warning.

**Vibe token semantics.** Vibe reports `input_tokens` *including* cached input (cached is a subset of reported input, not an additional quantity). The normalized session fields therefore split them: `input_tokens` = reported input minus cached input (uncached input), `output_tokens` = reported output, `cache_read_tokens` = cached input, `cache_create_tokens` = 0. Missing cached input defaults to zero. The reader caps cached input at reported input to match Vibe pricing. The API counts affected sessions in `vibe_cache_clamped_sessions` and flags each with `cache_clamped`. It exposes `reported_input_tokens`, `cached_input_tokens`, and `total_tokens`.

**Vibe pricing.** The provider model name takes precedence over the configured alias. Pricing uses one recorded model per session, so mid-session model changes can affect estimates. Cost uses the official global rates (per 1M tokens) from https://docs.mistral.ai/inference/pricing: Mistral 5 Flash (`mistral-5-0-flash`): input $0.21, cached input $0.025, output $0.6; Mistral 5 Nano (`mistral-5-0-nano`): input $0.105, cached input $0.0125, output $0.3; `zai-glm-5-3`: input $1.4, cached input $0.14, output $4.4; `zai-glm-5-3-flash`: input $0.15, cached input $0.03, output $0.5. Cost = uncached_input × input_rate + cached_input × cached_rate + output × output_rate. No regional multiplier is applied without explicit configuration. Unknown models never fall through to Claude fallback pricing: they are excluded from the cost total, flagged per session, counted in `unpriced_sessions`, and surfaced as a warning naming the models and rate URL. Mixed priced/unpriced selections return a numeric priced-session subtotal with `pricing_complete=false` — the UI labels the card "API Value (partial)" and the warning states the subtotal covers priced sessions only; all-unpriced selections return `cost=null`, rendered as `-`. Token totals are unaffected by pricing gaps.

**Pricing flags.** `pricing_complete` tracks coverage of discovered usage, `pricing_estimated` indicates that root rates were used for a subagent, and `usage_provisional` indicates a pending usage update. These can coexist. The card and `pricing_status` prioritize missing costs, then provisional usage, then estimated rates.

**API call counts.** Claude `api_calls` is the count of assistant messages. Vibe recovery journals can omit older calls. The API returns `api_calls=null` for selections containing Vibe sessions, and the dashboard explains the missing count in the API Calls tooltip.

**Workflow analysis is Claude-only.** The Analyze button is disabled for any selection containing Vibe sessions; Vibe transcript content is never sent to the Claude SDK or any external service. If the backend cannot serve events for a session (e.g. unsupported Vibe journal format), the session panel shows a clear message instead of breaking.

## Stack

- **Backend**: Python / FastAPI
- **Frontend**: Vanilla JS, Chart.js (CDN)
- **Container**: python:3.12-slim, non-root by default
