# Plain AEO Audit

**Live:** [aeo-audit-tool-black.vercel.app](https://aeo-audit-tool-black.vercel.app/)

## What It Does
Fires real buying-intent queries at Tavily's AI search engine, scores how often a company surfaces against its named competitors, then uses Claude to turn the results into a content-gap list and an executable 90-day growth plan — rendered as a single, shareable HTML report.

## Why It Is Useful
AEO (Answer Engine Optimization) — how a company shows up in ChatGPT, Perplexity, and AI Overviews — is becoming a real inbound channel for B2B software, but most teams have no visibility into it. This tool answers "where do we stand, and what do we do about it" with live data instead of guesswork, in the same format a growth or content team could act on Monday morning.

The repo root (`index.html`) is a pre-generated static report, deployable as-is (e.g. on Vercel). The `generator/` folder is the Python tool that produces it.

## How To Run It
1. Install dependencies:
   ```bash
   cd generator
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and add your keys:
   ```bash
   cp .env.example .env
   ```
   - `TAVILY_API_KEY` — [tavily.com](https://tavily.com/)
   - `ANTHROPIC_API_KEY` — [console.anthropic.com](https://console.anthropic.com/)
3. Run the audit against a config (see `examples/plain.json` for the shape):
   ```bash
   python audit.py --config examples/plain.json
   ```
   This writes `index.html` at the repo root by default.

### Auditing a different company
Copy `examples/plain.json`, fill in `company`, `icp`, `urls` (site pages to scrape for existing content), `competitors`, and 15-20 `queries` a real buyer would type, then run:
```bash
python audit.py --config examples/your-company.json --output ../your-report.html
```

## Stack
Python, Tavily Search API, Anthropic (Claude) API, Chart.js

## Author
Nick Roland | Built with Claude Code
