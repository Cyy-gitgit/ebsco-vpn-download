---
name: ebsco-vpn-download
description: Search and batch download papers from EBSCOhost via school VPN/proxy. User logs into VPN, Claude handles search + PDF download. Supports peer-reviewed, date range, and full-text filtering.
argument-hint: "[keyword] | [startYear endYear] | [count] | [outputDir] | [vpnDomain]"
---

# EBSCO VPN Paper Download

Batch search and download academic papers from EBSCOhost databases through school VPN/institutional proxy.

## Workflow

```
Start Chrome (debug) → Open school VPN (you login) → EBSCO (via VPN)
    → Auto-search → Batch download top N PDFs
```

## Prerequisites

1. **Chrome** started with remote debugging port:
   ```bash
   "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --remote-allow-origins=* --user-data-dir="C:\chrome-profile"
   ```
2. **Python 3.8+** with `websocket-client`:
   ```bash
   pip install websocket-client
   ```
3. **VPN access** to your institution's WebVPN or proxy

## Arguments

Pipe-delimited format (all optional, defaults shown):

| Field | Example | Default |
|-------|---------|---------|
| `keyword` | `FinTech` | *(prompts user)* |
| `startYear endYear` | `2016 2026` | `2016 2026` (last 10 years) |
| `count` | `20` | `10` |
| `outputDir` | `./papers` | `./ebsco_papers` |
| `vpnDomain` | `webvpn.upc.edu.cn` | *(uses first match from current Chrome tabs)* |

> **`vpnDomain`**: Your school's VPN domain (e.g. `webvpn.upc.edu.cn`, `vpn.tsinghua.edu.cn`). The script will auto-detect the VPN domain from your currently open Chrome tabs — only set this if auto-detect fails.

# EBSCO VPN Paper Download

Batch search and download academic papers from EBSCOhost databases through school VPN/institutional proxy.

## Workflow

```
Start Chrome (debug) → Open school VPN (you login) → EBSCO (via VPN)
    → Auto-search → Batch download top N PDFs
```

## Prerequisites

1. **Chrome** started with remote debugging port:
   ```bash
   "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --remote-allow-origins=* --user-data-dir="C:\chrome-profile"
   ```
2. **Python 3.8+** with `websocket-client`:
   ```bash
   pip install websocket-client
   ```
3. **VPN access** to your institution's WebVPN or proxy

## Arguments

Pipe-delimited format (all optional, defaults shown):

| Field | Example | Default |
|-------|---------|---------|
| `keyword` | `FinTech` | *(prompts user)* |
| `startYear endYear` | `2016 2026` | `2016 2026` (last 10 years) |
| `count` | `20` | `10` |
| `outputDir` | `./papers` | `./ebsco_papers` |

### Keywords note

EBSCO search language is English-only for the UI. Use English keywords (e.g. "financial technology", "digital banking", "blockchain finance"). The script runs the search on EBSCO's English interface via your institution's VPN proxy.

## Quick Start

1. Start Chrome in debug mode (see prerequisites)
2. Open your school VPN login page (e.g. `https://webvpn.upc.edu.cn`), log in
3. Run the skill via Claude:
   ```
   /ebsco-vpn-download FinTech | 2016 2026 | 20 | ./papers
   ```
4. The script will:
   - Open a new tab in your Chrome
   - Navigate to EBSCO via VPN
   - Search with your keyword + filters
   - Download PDFs one by one
   - Save to output directory

## File Structure

```
ebsco-vpn-download/
  SKILL.md
  scripts/
    ebsco_vpn_download.py
```

## Output

- `NN_title.pdf` — sequentially numbered PDF files
- `ebsco_papers_list.json` — paper metadata (titles, URLs, record IDs)

## How It Works

The script uses Chrome DevTools Protocol (CDP) to control your browser:

1. **Search & filter** — fills the EBSCO advanced search form, checks "peer-reviewed" and "last 10 years" filters, triggers search
2. **Get PDF URL** — for each paper, navigates to the detail page and calls EBSCO's `linkprocessor/v2-pdf-full-text` API (runs inside the browser so it goes through VPN)
3. **Download** — navigates to the PDF URL (resolves via VPN proxy), then uses `Page.printToPDF` to capture the document
4. **Save** — decodes base64 and writes to disk

The key insight: `fetch()` inside `page.evaluate()` runs in the browser context, so it goes through your VPN/proxy session automatically. Direct HTTP requests (`requests`/`curl`) would be blocked.

## Known Limitations

- Some papers may not have full-text PDF available (EBSCO shows abstract only)
- Downloaded file size may be 100-250KB for EBSCO's "Research Databases" PDF (preview/print quality)
- The script processes papers sequentially with delays to avoid rate limiting
- Per-page results are limited to 10 by EBSCO's search interface (the script handles this by scrolling results)

## Troubleshooting

| Problem | Solution |
|---------|----------|
| "no PDF URL" for all papers | Check VPN login — reopen VPN page and re-login |
| "Failed to fetch" when downloading | The PDF is from a cross-origin CDN; this is normal — `printToPDF` handles it |
| Small files (~20KB) are webpage screenshots | The script auto-skips files under 80KB; these are EBSCO viewer pages without printable PDF |
| Chrome connection refused | Ensure Chrome started with `--remote-debugging-port=9222 --remote-allow-origins=*` |
