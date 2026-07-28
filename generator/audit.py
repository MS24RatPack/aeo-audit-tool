#!/usr/bin/env python3
"""
AEO Audit + 90-Day Growth Plan
Fires buying-intent queries at Tavily's AI search, scores a company against
its competitors, then has Claude turn the results into a content-gap list
and an executable 90-day plan. Renders everything to a single HTML report.

Usage:
    python3 audit.py --config examples/plain.json
    python3 audit.py --config examples/plain.json --output report.html

By default, output is written to index.html at the repo root (one level up
from this file) so it can be served directly as a static site (e.g. Vercel).
"""

import os
import re
import json
import time
import argparse
import requests
from datetime import datetime
from anthropic import Anthropic
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

TAVILY_KEY = os.getenv("TAVILY_API_KEY")
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")

client = Anthropic(api_key=ANTHROPIC_KEY)


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    required = ["company", "icp", "urls", "competitors", "queries"]
    missing = [k for k in required if not cfg.get(k)]
    if missing:
        raise ValueError(f"Config {path} is missing required field(s): {', '.join(missing)}")

    # the audited company is always tracked alongside its competitors
    cfg["all_companies"] = [cfg["company"]] + list(cfg["competitors"])
    return cfg


def query_tavily(prompt):
    url = "https://api.tavily.com/search"
    payload = {
        "api_key": TAVILY_KEY,
        "query": prompt,
        "search_depth": "advanced",
        "include_answer": True,
        "max_results": 5,
    }
    try:
        r = requests.post(url, json=payload, timeout=30)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"    Tavily error: {e}")
        return None


def score_response(response, companies):
    scores = {c: 0 for c in companies}
    appeared = {c: False for c in companies}

    if not response:
        return scores, appeared

    answer = (response.get("answer") or "").lower()
    results = response.get("results", [])

    for comp in companies:
        comp_lower = comp.lower()
        if comp_lower in answer:
            scores[comp] += 2
            appeared[comp] = True
        for result in results:
            text = " ".join([
                result.get("content", ""),
                result.get("title", ""),
                result.get("url", ""),
            ]).lower()
            if comp_lower in text:
                scores[comp] += 1
                appeared[comp] = True

    return scores, appeared


def scrape_company_content(urls):
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    items = []

    for url in urls:
        try:
            r = requests.get(url, headers=headers, timeout=15)
            soup = BeautifulSoup(r.text, "html.parser")
            texts = [
                t.get_text(strip=True)
                for t in soup.find_all(["h1", "h2", "h3", "a", "p"])
                if len(t.get_text(strip=True)) > 10
            ]
            items.extend(texts[:60])
            print(f"    Scraped {len(texts)} items from {url}")
        except Exception as e:
            print(f"    Could not scrape {url}: {e}")

    # deduplicate while preserving order
    seen = set()
    deduped = []
    for item in items:
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped


def parse_json(text, label=""):
    text = text.strip()

    # Direct parse
    try:
        return json.loads(text)
    except Exception:
        pass

    # Markdown code block
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except Exception:
            pass

    # Brace-match — walks chars to find balanced JSON object or array
    for opener, closer in [('{', '}'), ('[', ']')]:
        start = text.find(opener)
        if start == -1:
            continue
        depth = 0
        end = -1
        for idx in range(start, len(text)):
            if text[idx] == opener:
                depth += 1
            elif text[idx] == closer:
                depth -= 1
                if depth == 0:
                    end = idx
                    break
        if end != -1:
            snippet = text[start:end + 1]
            try:
                return json.loads(snippet)
            except Exception as e:
                print(f"    [parse_json{' ' + label if label else ''}] brace-match failed: {e}")
                print(f"    Response tail: ...{text[-200:]}")

    return None


def clean(text):
    """Replace em dashes and smart quotes with plain ASCII equivalents."""
    return (
        text
        .replace("—", " - ")   # em dash
        .replace("–", "-")      # en dash
        .replace("‘", "'")      # left single quote
        .replace("’", "'")      # right single quote
        .replace("“", '"')      # left double quote
        .replace("”", '"')      # right double quote
    )


def analyze_gaps(company, icp, content_items, prompt_results):
    content_summary = "\n".join(content_items[:80]) if content_items else "Could not retrieve content"

    sample_answers = []
    for prompt, result in prompt_results[:6]:
        if result and result.get("answer"):
            sample_answers.append(f"Q: {prompt}\nAI Answer: {result['answer'][:400]}")

    prompt_text = f"""You are a B2B SaaS growth strategist auditing {company}'s AEO (Answer Engine Optimization).

{company}'s ICP: {icp}.

{company}'s current public content (blog posts, docs headings, site copy):
{content_summary}

Sample AI search engine responses for buying queries in {company}'s category (where {company} is often absent):
{chr(10).join(sample_answers)}

Identify exactly 5 content gaps — specific articles or pages {company} is missing that would help them surface in AI search when their ICP evaluates this category.

For each gap return:
- title: specific article title
- rationale: 1-2 sentences on why this captures AEO value
- priority: "High" or "Medium"
- target_query: the exact buyer query this captures

Return ONLY a valid JSON array. No explanation outside the JSON."""

    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1500,
        messages=[{"role": "user", "content": prompt_text}],
    )

    result = parse_json(response.content[0].text)
    if isinstance(result, list):
        return result
    return []


def generate_plan(company, icp, total_scores, gaps, target_rate):
    sorted_comps = sorted(total_scores.items(), key=lambda x: x[1], reverse=True)
    rank = next((i + 1 for i, (c, _) in enumerate(sorted_comps) if c == company), "N/A")
    top_3 = sorted_comps[:3]
    gap_titles = [g.get("title", "") for g in gaps]

    prompt_text = f"""You are a growth operator writing a 90-day AEO + growth plan for {company}.

AEO Audit Data:
- {company} appeared in {target_rate:.0%} of AI search queries tested
- Competitor AEO ranking: {', '.join(f"{c} ({s}pts)" for c, s in top_3)}
- {company} is ranked #{rank} of {len(sorted_comps)} in AI engine visibility
- Top content gaps: {', '.join(f'"{t}"' for t in gap_titles)}

{company}'s ICP: {icp}.

Write a 90-day plan in 3 phases. Each phase has 3-4 actions.

Each action must be:
- Specific enough to start Monday (not "improve AEO" — say "publish X targeting Y query")
- Grounded in the audit data above
- Tailored to {company}'s ICP

Also write 2-3 sentences: "One thing {company} is doing wrong on AEO today" — honest, direct, data-grounded.

Return ONLY valid JSON matching this exact structure:
{{
  "honest_assessment": "string",
  "phases": [
    {{
      "name": "Phase 1: Foundation",
      "days": "Days 1-30",
      "actions": [
        {{
          "action": "string",
          "how": "string",
          "success_metric": "string"
        }}
      ]
    }}
  ]
}}"""

    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=6000,
        messages=[{"role": "user", "content": prompt_text}],
    )

    result = parse_json(response.content[0].text, label="plan")
    if isinstance(result, dict) and "phases" in result:
        return result
    # Fallback: surface the raw text so it's obvious something went wrong
    print("  [generate_plan] JSON parse failed — raw response:")
    print(response.content[0].text[:500])
    return {"honest_assessment": "Plan generation failed — re-run the script.", "phases": []}


def build_html(company, total_scores, target_rate, target_appearances, gaps, plan, query_count):
    sorted_comps = sorted(total_scores.items(), key=lambda x: x[1], reverse=True)
    rank = next((i + 1 for i, (c, _) in enumerate(sorted_comps) if c == company), "N/A")

    comp_labels = json.dumps([c for c, _ in sorted_comps])
    comp_scores_js = json.dumps([s for _, s in sorted_comps])
    comp_colors = json.dumps(["#b3492d" if c == company else "#d8d2c4" for c, _ in sorted_comps])

    gaps_html = ""
    for i, gap in enumerate(gaps, 1):
        badge_color = "#54633f" if gap.get("priority") == "High" else "#a9762c"
        gaps_html += f"""
        <div class="gap-card">
          <div class="gap-header">
            <span class="gap-num">{i:02d}</span>
            <span class="gap-title">{clean(gap.get('title', ''))}</span>
            <span class="badge" style="background:{badge_color}">{gap.get('priority', 'Medium')}</span>
          </div>
          <p class="gap-body">{clean(gap.get('rationale', ''))}</p>
          <p class="gap-query">Captures: <em>&ldquo;{clean(gap.get('target_query', ''))}&rdquo;</em></p>
        </div>"""

    phase_colors = ["#b3492d", "#54633f", "#3a3632"]
    plan_html = ""
    for i, phase in enumerate(plan.get("phases", [])):
        color = phase_colors[i % len(phase_colors)]
        actions_html = ""
        for action in phase.get("actions", []):
            actions_html += f"""
            <div class="action">
              <div class="action-title">{clean(action.get('action', ''))}</div>
              <div class="action-detail"><strong>How:</strong> {clean(action.get('how', ''))}</div>
              <div class="action-win"><strong>Win looks like:</strong> {clean(action.get('success_metric', ''))}</div>
            </div>"""
        plan_html += f"""
        <div class="phase" style="border-left:3px solid {color}">
          <div class="phase-top">
            <span class="phase-name" style="color:{color}">{clean(phase.get('name', ''))}</span>
            <span class="phase-days">{clean(phase.get('days', ''))}</span>
          </div>
          {actions_html}
        </div>"""

    honest = clean(plan.get("honest_assessment", ""))
    now = datetime.now().strftime("%B %d, %Y")
    now_month = datetime.now().strftime("%B %Y")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{company} AEO Audit + 90-Day Growth Plan</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600;9..144,700&family=IBM+Plex+Mono:wght@500;600&family=Source+Serif+4:opsz,wght@8..60,400;8..60,600&display=swap" rel="stylesheet">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
:root{{
  --paper:#f5f2ea; --paper-raised:#fffdf8; --ink:#241f1a; --ink-soft:#5c5347;
  --rule:#ddd5c4; --rust:#b3492d; --olive:#54633f; --ochre:#a9762c;
  --serif:'Fraunces',ui-serif,Georgia,serif; --mono:'IBM Plex Mono',ui-monospace,monospace;
  --body:'Source Serif 4',Georgia,'Times New Roman',serif;
}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:var(--body);background:var(--paper);color:var(--ink);line-height:1.6}}
@media (prefers-reduced-motion: no-preference){{
  .reveal{{opacity:0;transform:translateY(14px);transition:opacity .6s ease,transform .6s ease}}
  .reveal.in{{opacity:1;transform:translateY(0)}}
}}
.hero{{background:var(--ink);color:var(--paper);padding:64px 48px;display:grid;grid-template-columns:1.5fr 1fr;gap:40px;align-items:end}}
.hero .eyebrow{{font-family:var(--mono);font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#a89f8f;margin-bottom:18px}}
.hero h1{{font-family:var(--serif);font-size:clamp(30px,4vw,46px);font-weight:600;margin-bottom:14px;letter-spacing:-.01em;line-height:1.08}}
.hero .sub{{color:#c9c1b2;font-size:15px;max-width:520px;line-height:1.7}}
.hero .meta{{display:flex;flex-direction:column;gap:14px;border-left:1px solid #46403a;padding-left:28px}}
.hero .meta-item{{font-size:12px;font-family:var(--mono);color:#a89f8f}}
.hero .meta-item strong{{display:block;color:var(--paper);font-family:var(--body);font-size:14px;margin-top:2px;font-weight:600}}
.wrap{{max-width:920px;margin:0 auto;padding:56px 32px 32px;display:grid;grid-template-columns:56px 1fr;gap:0 28px}}
.rail{{font-family:var(--mono);font-size:11px;color:var(--ink-soft);writing-mode:vertical-rl;text-orientation:mixed;letter-spacing:.08em}}
.section{{grid-column:2}}
.eyebrow-sm{{font-family:var(--mono);font-size:11px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-soft);margin-bottom:8px}}
h2{{font-family:var(--serif);font-size:26px;font-weight:600;margin-bottom:30px;letter-spacing:-.01em}}
h3{{font-family:var(--serif);font-size:17px;font-weight:600;margin-bottom:14px;color:var(--ink)}}
.stats{{display:grid;grid-template-columns:repeat(3,1fr);gap:1px;background:var(--rule);border:1px solid var(--rule);margin-bottom:32px}}
.stat{{background:var(--paper-raised);padding:26px 20px;text-align:left}}
.stat-val{{font-family:var(--mono);font-size:34px;font-weight:600;color:var(--rust);letter-spacing:-.02em}}
.stat-lbl{{font-size:12px;color:var(--ink-soft);margin-top:6px;line-height:1.4}}
.card{{background:var(--paper-raised);border:1px solid var(--rule);padding:32px;margin-bottom:20px}}
.chart-wrap{{position:relative;height:260px}}
.gap-card{{border:1px solid var(--rule);padding:20px;margin-bottom:12px;transition:box-shadow .2s ease,transform .2s ease}}
.gap-card:hover{{box-shadow:0 6px 20px rgba(36,31,26,.08);transform:translateY(-2px)}}
.gap-card:last-child{{margin-bottom:0}}
.gap-header{{display:flex;align-items:flex-start;gap:12px;margin-bottom:9px}}
.gap-num{{font-family:var(--mono);font-size:11px;font-weight:600;color:var(--ink-soft);margin-top:3px}}
.gap-title{{font-family:var(--serif);font-weight:600;font-size:15px;flex:1;line-height:1.4}}
.badge{{font-family:var(--mono);font-size:10px;font-weight:600;color:#fff;padding:3px 10px;white-space:nowrap;margin-top:2px;flex-shrink:0}}
.gap-body{{font-size:13.5px;color:var(--ink-soft);margin-bottom:6px;line-height:1.6}}
.gap-query{{font-size:12px;color:var(--ink-soft);font-family:var(--mono)}}
.divider{{height:1px;background:var(--rule);margin:52px 0}}
.honest{{background:#f1e6d8;border:1px solid #e0c9a6;padding:24px;margin-bottom:32px}}
.honest .hl{{font-family:var(--mono);font-size:11px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#7a4a1f;margin-bottom:10px}}
.honest p{{font-size:14px;color:#4a3216;line-height:1.75}}
.phase{{background:var(--paper-raised);border:1px solid var(--rule);padding:28px;margin-bottom:16px}}
.phase-top{{display:flex;justify-content:space-between;align-items:center;margin-bottom:20px}}
.phase-name{{font-family:var(--serif);font-weight:600;font-size:16px}}
.phase-days{{font-family:var(--mono);font-size:11px;background:var(--paper);padding:5px 12px;color:var(--ink-soft)}}
.action{{padding:16px 0;border-bottom:1px solid var(--rule)}}
.action:last-child{{border-bottom:none;padding-bottom:0}}
.action-title{{font-weight:600;font-size:14px;margin-bottom:6px}}
.action-detail{{font-size:13px;color:var(--ink-soft);margin-bottom:4px;line-height:1.6}}
.action-win{{font-size:13px;color:var(--olive);font-weight:600}}
footer{{text-align:center;padding:32px;font-size:12px;font-family:var(--mono);color:var(--ink-soft);border-top:1px solid var(--rule);margin-top:16px}}
@media(max-width:700px){{
  .hero{{grid-template-columns:1fr;padding:40px 24px}}
  .hero .meta{{border-left:none;padding-left:0;border-top:1px solid #46403a;padding-top:20px}}
  .stats{{grid-template-columns:1fr}}
  .wrap{{grid-template-columns:1fr;padding:40px 20px}}
  .rail{{display:none}}
  .section{{grid-column:1}}
}}
</style>
</head>
<body>

<div class="hero">
  <div>
    <div class="eyebrow">AEO Audit &middot; {company}</div>
    <h1>{company} AEO Audit &amp; 90-Day Growth Plan</h1>
    <p class="sub">Live analysis of {company}'s AI engine visibility across {query_count} buying-intent queries, benchmarked against {len(total_scores) - 1} competitors. Section 2 is an executable plan grounded in what the data actually shows.</p>
  </div>
  <div class="meta">
    <div class="meta-item">Prepared by<strong>Nick Roland</strong></div>
    <div class="meta-item">Date<strong>{now}</strong></div>
    <div class="meta-item">Data source<strong>Tavily AI Search + Claude</strong></div>
    <div class="meta-item">Queries tested<strong>{query_count}</strong></div>
  </div>
</div>

<div class="wrap">
  <div class="rail">SCROLL</div>
  <div class="section">

  <div class="card reveal" style="border-left:3px solid var(--rust);margin-bottom:36px">
    <h3 style="margin-bottom:10px">About This Audit</h3>
    <p style="font-size:14px;color:var(--ink-soft);line-height:1.75">This tool audits how {company} performs in AI-powered search engines — a channel that increasingly drives inbound for B2B software. It fires {query_count} real buying-intent queries at Tavily's AI search engine, then scores how often {company} surfaces versus its competitors. Every data point is pulled live at runtime — no manual research, no static assumptions. Section 1 shows where {company} stands today. Section 2 translates those findings into a specific, executable 90-day growth plan.</p>
  </div>

  <div class="eyebrow-sm" style="margin-top:0">Section 1</div>
  <h2>AEO Audit: How {company} Shows Up in AI Search</h2>

  <div class="stats reveal">
    <div class="stat">
      <div class="stat-val">{target_rate:.0%}</div>
      <div class="stat-lbl">{company}'s AEO appearance rate<br>across {query_count} queries</div>
    </div>
    <div class="stat">
      <div class="stat-val">#{rank}</div>
      <div class="stat-lbl">Rank vs {len(total_scores)} competitors<br>tested</div>
    </div>
    <div class="stat">
      <div class="stat-val">{target_appearances}</div>
      <div class="stat-lbl">Queries where {company}<br>surfaced (of {query_count})</div>
    </div>
  </div>

  <div class="card reveal">
    <h3>Competitor AEO Visibility Score</h3>
    <p style="font-size:13px;color:var(--ink-soft);margin-bottom:20px">Scoring: 2&thinsp;pts for mention in AI-generated answer &middot; 1&thinsp;pt per result citation &middot; {query_count} queries tested &middot; {company} highlighted in rust</p>
    <div class="chart-wrap"><canvas id="chart"></canvas></div>
  </div>

  <div class="card reveal">
    <h3>Content Gaps &mdash; What {company} Is Missing</h3>
    <p style="font-size:13px;color:var(--ink-soft);margin-bottom:18px">Topics that would capture high-intent AI search queries where {company} doesn't currently surface. Each one is a specific article or page, ready to brief.</p>
    {gaps_html}
  </div>

  <div class="divider"></div>

  <div class="eyebrow-sm">Section 2</div>
  <h2>90-Day Growth Plan</h2>

  <div class="honest reveal">
    <div class="hl">One thing {company} is doing wrong on AEO today</div>
    <p>{honest}</p>
  </div>

  {plan_html}

  </div>
</div>

<footer>
  Prepared by Nick Roland &nbsp;&middot;&nbsp; Built with Tavily Search API + Claude API &nbsp;&middot;&nbsp; {now_month}
</footer>

<script>
new Chart(document.getElementById('chart'), {{
  type: 'bar',
  data: {{
    labels: {comp_labels},
    datasets: [{{
      data: {comp_scores_js},
      backgroundColor: {comp_colors},
      borderRadius: 2,
      borderSkipped: false,
    }}]
  }},
  options: {{
    responsive: true,
    maintainAspectRatio: false,
    plugins: {{ legend: {{ display: false }} }},
    scales: {{
      y: {{
        beginAtZero: true,
        grid: {{ color: '#ddd5c4' }},
        ticks: {{ font: {{ family: 'IBM Plex Mono', size: 11 }} }}
      }},
      x: {{
        grid: {{ display: false }},
        ticks: {{ font: {{ family: 'IBM Plex Mono', size: 11, weight: '600' }} }}
      }}
    }}
  }}
}});

if (window.matchMedia('(prefers-reduced-motion: no-preference)').matches) {{
  const io = new IntersectionObserver((entries) => {{
    entries.forEach(e => {{ if (e.isIntersecting) {{ e.target.classList.add('in'); io.unobserve(e.target); }} }});
  }}, {{ threshold: 0.12 }});
  document.querySelectorAll('.reveal').forEach(el => io.observe(el));
}} else {{
  document.querySelectorAll('.reveal').forEach(el => el.classList.add('in'));
}}
</script>
</body>
</html>"""


def main():
    parser = argparse.ArgumentParser(description="AEO Audit + 90-Day Growth Plan")
    parser.add_argument("--config", default="examples/plain.json", help="Path to a company config JSON file")
    parser.add_argument("--output", default=None, help="Output HTML path (default: index.html next to the script)")
    args = parser.parse_args()

    cfg = load_config(args.config)
    company = cfg["company"]
    companies = cfg["all_companies"]
    queries = cfg["queries"]

    print("\n" + "=" * 52)
    print(f"  {company} AEO Audit")
    print("  Prepared by Nick Roland")
    print("=" * 52 + "\n")

    # Step 1: AEO queries
    print(f"[1/4] Running {len(queries)} AEO queries via Tavily...\n")
    total_scores = {c: 0 for c in companies}
    target_appearances = 0
    prompt_results = []

    for i, prompt in enumerate(queries):
        print(f"  [{i + 1:02d}/{len(queries)}] {prompt[:65]}...")
        result = query_tavily(prompt)
        prompt_results.append((prompt, result))

        scores, appeared = score_response(result, companies)
        for c, s in scores.items():
            total_scores[c] += s
        if appeared.get(company):
            target_appearances += 1

        time.sleep(0.8)

    target_rate = target_appearances / len(queries)
    sorted_c = sorted(total_scores.items(), key=lambda x: x[1], reverse=True)
    print(f"\n  {company}: {target_appearances}/{len(queries)} queries ({target_rate:.0%} appearance rate)")
    print(f"  Rankings: {sorted_c}\n")

    # Step 2: Scrape company content
    print(f"[2/4] Scraping {company}'s content inventory...\n")
    content = scrape_company_content(cfg["urls"])
    print(f"\n  Retrieved {len(content)} content items\n")

    # Step 3: Gap analysis
    print("[3/4] Analyzing content gaps with Claude...\n")
    gaps = analyze_gaps(company, cfg["icp"], content, prompt_results)
    print(f"  Identified {len(gaps)} content gaps\n")

    # Step 4: 90-day plan
    print("[4/4] Generating 90-day growth plan with Claude...\n")
    plan = generate_plan(company, cfg["icp"], total_scores, gaps, target_rate)
    print("  Plan generated\n")

    # Build + save HTML
    print("Building HTML report...")
    html = build_html(company, total_scores, target_rate, target_appearances, gaps, plan, len(queries))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    output = args.output or os.path.join(repo_root, "index.html")
    with open(output, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"\nDone. Report saved: {output}")
    print("Open it in a browser.\n")


if __name__ == "__main__":
    main()
