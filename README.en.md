# Visualize_Stock

**One canvas where a human and an AI research US equities together.**

Drag a support line, or shrink the strategy window from 50 bars to 30 — the workbench recomputes every metric, and the AI immediately tells you **which signal changed, why it changed**, and draws its conclusion back onto the same chart.

[简体中文](README.md) · **English**

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-57%20passed-brightgreen)](tests/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Live](https://img.shields.io/badge/live-fin.wyx--ai.com-ff6b35)](https://fin.wyx-ai.com)

---

## Demo (73 seconds)

[![Visualize_Stock demo: open a tab, read the 1D chart, let the agent draw while it talks](assets/video/poster_en.png)](assets/video/visualize_stock_demo_en.mp4)

▶ Click the poster to watch on GitHub's player page, or download [`visualize_stock_demo_en.mp4`](assets/video/visualize_stock_demo_en.mp4) (1440×900 · 68s · H.264).

<!--
Why a poster link instead of a <video> tag:
GitHub only renders an inline player for videos uploaded to its own user-attachments store.
A <video src="assets/..."> pointing at a repo file shows nothing (CSP blocks it too).
To get true inline playback, drag the mp4 into the README editor on github.com, copy the
resulting https://github.com/user-attachments/assets/xxxx URL, and swap it in here.
-->


> Live site: **[https://fin.wyx-ai.com](https://fin.wyx-ai.com)** — works out of the box with a built-in free model, no API key required.

---

## The problem

Most charting tools let you draw on a chart, but that's where it stops. Change a parameter and you're left eyeballing whether a signal moved. Ask an AI "why", and you get generic market commentary — because it cannot see what is on your chart.

This project takes a different route: **put the AI and the user in the same coordinate system.**

1. **Numbers are computed, not guessed.** Pivots, boxes, gaps, volume percentiles and risk R:R all come from deterministic algorithms (`src/engine/`). The model only interprets and decides which tool to call.
2. **Every stroke the AI draws is an addressable object.** Each line has an ID, and each explanation paragraph is bound 1:1 to its layers — click a sentence, its lines light up.
3. **The AI knows what changed after you edit.** Dragging a line emits a structured delta (`action_deltas`), so the model receives "old → new" values instead of a new screenshot.

---

## Capabilities

### Charts & data

- **Parallel multi-timeframe resampling** (`src/engine/resampler.py`): daily bars are the single authoritative source; `1D / 1W / 1M / 1Q` are synthesized in parallel with full `source_days / source_bars` provenance, preserving volume across holiday-shortened and year-straddling weeks.
- **US 23/5 session alignment** (`src/providers/us_equity.py`): DST-aware via `America/New_York`, five segments (overnight / pre-market / regular / after-hours / clearing window). Overnight trades are attributed to the **next trading day** per SEC and DTCC rules — no phantom Sunday candles.
- **Honest intraday rendering**: gaps wider than 6 minutes break the line; continuous stretches connect, gaps render as isolated dots — so missing data is never misread as a crash.
- **Event pins and a forward catalyst rail** (`src/engine/pin_detector.py`): earnings `E`, splits `S`, dividends `D`, gap/volume anomalies `!`, snapped forward across weekends and holidays; announced catalysts mapped proportionally onto the right-hand axis.
- **Volume percentile band**: trailing 20-period `P10–P90` reference band with coverage stats.
- **Full-market symbol search**: 518 core names with Chinese labels, plus a 10,338-ticker universe (SEC + S&P 500 + Nasdaq 100 cross-validated). `NVDA`, `英伟达`, or `BRK-B` all resolve in milliseconds.

### Human–AI collaboration

- **Draw while talking** (`src/agent/orchestrator.py`): a proper ReAct loop (Reason → Act → Observe → repeat). The model reads the structure caliper first, then calls geometry brushes step by step, streaming each round's delta to the client — **first token in ~0.1s**.
- **Intent-scoped tool sets**: 0 tools for pure Q&A, 4 for workbench actions, 10 for drawing. Every schema you don't attach is prefill you don't pay for each round, and it stops the model from calling tools just to call them.
- **Run-based execution** (`src/storage/run_store.py`): generation runs on a background thread, so closing a tab or refreshing never loses an answer. Reconnect by sequence number; the run you're actually viewing gets promoted to the front of the queue.
- **Physically isolated threads**: each sheet binds its own `thread_id`, so switching to "AAPL analysis" can never leak "NVDA analysis" context.
- **Multimodal attachments**: images, video and audio are routed by model capability — a text-only model is never force-fed a video.
- **Key vault** (`src/storage/secret_vault.py`): API keys stay in `.env` or local SQLite; the frontend only ever sees a mask. On the public deployment, writes to `/api/llm/config` are rejected with 403 and the server holds the key.

### Region-aware UI

- **Bilingual interface** (`src/app/locale.py` + `src/app/static/i18n.js`): resolved from Cloudflare's `CF-IPCountry` — Simplified Chinese for mainland China, English elsewhere; `?lang=zh|en` overrides and persists in a cookie.

---

## Stack

| Layer | Choice |
|---|---|
| Backend | FastAPI + Uvicorn, 38 routes, SSE streaming |
| Frontend | Vanilla HTML/CSS/Canvas — no framework, no build step |
| Storage | SQLite locally; Firestore for hosted guest workspaces |
| Models | OpenAI-compatible protocol; OpenRouter / DeepSeek / Zhipu / Kimi / MiniMax / Qwen / Gemini, one-click switch |
| Deploy | Docker → Cloud Run, single resident instance with 0%-traffic previews |

---

## Layout

```
src/
├── agent/        orchestrator, tool schemas, prompts, catalyst curation
├── app/          FastAPI entry, locale layer, public guard, static frontend
├── engine/       resampling, structure caliper, pin detection, risk math
├── providers/    market data, quote hub, LLM gateway
└── storage/      SQLite stores, thread repo, key vault, run registry
tests/            57 automated tests (pytest)
assets/video/     demo videos and posters
```

---

## Quick start

```bash
# 1. Environment (Python 3.12+)
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1

# 2. Dependencies
pip install -r requirements.txt

# 3. Configure a model (optional — a deterministic local preview runs without one)
cp .env.example .env             # fill in your own key

# 4. Tests
pytest -x

# 5. Run (open http://127.0.0.1:8000)
uvicorn app.server:app --reload --app-dir src
```

---

## Status

| State | What |
|---|---|
| **Verified** | Resampling conservation, 23/5 session attribution, pin roll-forward, thread isolation, key masking, SSE streaming, run-based execution, region-aware locale, full-market search (`57 passed`) |
| **Prototype** | Drag-to-recompute, multi-symbol comparison from a shared origin, drag-delta attribution, bar-by-bar replay |
| **In progress** | Trendline anchor disagreement, cross-symbol relative-strength resonance |

---

## Disclaimer

This project is for personal financial-engineering study, data-visualization research and trading-discipline journaling. It is **not investment advice** and does not constitute any recommendation to buy or sell securities. Market data comes from public endpoints and may be delayed or incomplete; any decision made from it is your own responsibility.

## License

[Apache-2.0](LICENSE)
