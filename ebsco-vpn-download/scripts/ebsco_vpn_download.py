# -*- coding: utf-8 -*-
"""
EBSCO VPN Paper Download Tool
================================
Connects to an already-open Chrome browser via Chrome DevTools Protocol,
automates EBSCOhost advanced search through school VPN, and batch downloads PDFs.

Flow:
  1. Connect to Chrome CDP (must be started with --remote-debugging-port=9222)
  2. Navigate to EBSCO via VPN
  3. Search with keyword + filters (peer-reviewed, last 10 years)
  4. Get PDF URLs from each paper's detail page (via EBSCO linkprocessor API)
  5. Navigate to PDF URL (through VPN proxy) and capture via Page.printToPDF

Usage:
  python ebsco_vpn_download.py "FinTech | 2016 2026 | 20 | ./papers"
"""

import json
import os
import re
import sys
import time
import base64
import urllib.request
import urllib.parse
from datetime import datetime, timezone


# ── Safe print for Windows console ──────────────────────────────────────────
def sp(*args, **kwargs):
    """Safe print - handles UnicodeEncodeError on Windows terminals."""
    text = " ".join(str(a) for a in args)
    try:
        print(text, **kwargs, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", errors="replace").decode(), **kwargs, flush=True)


# ── Argument parsing ────────────────────────────────────────────────────────
def parse_params(raw_args: str) -> dict:
    """
    Parse pipe-delimited or space-delimited arguments.
    Formats: "keyword | startYear endYear | count | outputDir | vpnDomain"
    """
    params = {
        "keyword": "",
        "start_year": 2016,
        "end_year": 2026,
        "count": 10,
        "output_dir": "",
        "vpn_domain": "",
    }

    if not raw_args or not raw_args.strip():
        return params

    raw = raw_args.strip()

    # Try pipe-delimited first
    if "|" in raw:
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) >= 1 and parts[0]:
            params["keyword"] = parts[0]
        if len(parts) >= 2 and parts[1]:
            years = parts[1].split()
            if len(years) >= 1 and years[0].isdigit():
                params["start_year"] = int(years[0])
            if len(years) >= 2 and years[1].isdigit():
                params["end_year"] = int(years[1])
        if len(parts) >= 3 and parts[2].isdigit():
            params["count"] = int(parts[2])
        if len(parts) >= 4 and parts[3]:
            params["output_dir"] = parts[3]
        if len(parts) >= 5 and parts[4]:
            params["vpn_domain"] = parts[4]
    else:
        # Space-delimited
        parts = raw.split()
        if parts:
            params["keyword"] = parts[0]
        if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
            params["start_year"] = int(parts[1])
            params["end_year"] = int(parts[2])
        if len(parts) >= 4 and parts[3].isdigit():
            params["count"] = int(parts[3])
        if len(parts) >= 5:
            params["output_dir"] = parts[4]
        if len(parts) >= 6:
            params["vpn_domain"] = parts[5]

    return params


# ── Chrome CDP connection ───────────────────────────────────────────────────
class ChromeCDP:
    """Minimal Chrome DevTools Protocol client over WebSocket."""

    def __init__(self, port=9222):
        self.port = port
        self.ws = None
        self._msg_id = 0

    def connect(self, tab_filter=None):
        """Connect to Chrome CDP. If tab_filter is a callable, use it to pick a tab."""
        import websocket

        # List tabs
        tabs = json.loads(
            urllib.request.urlopen(f"http://localhost:{self.port}/json").read()
        )
        if not tabs:
            raise RuntimeError("No Chrome tabs found. Is Chrome running with --remote-debugging-port?")

        # Filter out blank/empty tabs
        valid_tabs = [t for t in tabs if t.get("url") and t.get("webSocketDebuggerUrl")]
        if not valid_tabs:
            raise RuntimeError("No valid tabs found in Chrome.")

        # Pick tab
        target = None
        if tab_filter:
            target = next((t for t in valid_tabs if tab_filter(t)), None)

        if not target:
            # Default: use first non-chrome:// tab, or first tab
            target = next((t for t in valid_tabs if not t["url"].startswith("chrome://")), valid_tabs[0])

        ws_url = target["webSocketDebuggerUrl"]
        sp(f"[CDP] Connecting to: {target.get('title', '')[:40]}  {target.get('url', '')[:60]}...")
        self.ws = websocket.create_connection(ws_url, timeout=30)
        return self

    def send(self, method, params=None):
        """Send a CDP command and wait for response."""
        self._msg_id += 1
        msg = {"id": self._msg_id, "method": method}
        if params:
            msg["params"] = params
        self.ws.send(json.dumps(msg))
        while True:
            resp = json.loads(self.ws.recv())
            if resp.get("id") == self._msg_id:
                return resp.get("result", {})

    def evaluate(self, js_expr, await_promise=False, timeout=15):
        """Evaluate JavaScript in the page. Returns the result value."""
        params = {
            "expression": js_expr,
            "returnByValue": True,
        }
        if await_promise:
            params["awaitPromise"] = True

        self._msg_id += 1
        msg = {"id": self._msg_id, "method": "Runtime.evaluate", "params": params}
        self.ws.send(json.dumps(msg))

        deadline = time.time() + timeout
        while time.time() < deadline:
            self.ws.settimeout(min(5, deadline - time.time()))
            try:
                resp = json.loads(self.ws.recv())
                if resp.get("id") == self._msg_id:
                    return resp.get("result", {}).get("value")
            except:
                break
        return None

    def navigate(self, url):
        """Navigate to a URL."""
        return self.send("Page.navigate", {"url": url})

    def close(self):
        if self.ws:
            self.ws.close()


# ── EBSCO downloader ────────────────────────────────────────────────────────
class EBSCODownloader:

    def __init__(self, cdp: ChromeCDP, output_dir: str, vpn_domain: str = ""):
        self.cdp = cdp
        self.output_dir = output_dir
        self.vpn_domain = vpn_domain
        self.ebsco_domain = ""
        os.makedirs(output_dir, exist_ok=True)

    def detect_vpn_domain(self) -> str:
        """Auto-detect the VPN domain from open Chrome tabs."""
        if self.vpn_domain:
            return self.vpn_domain
        try:
            tabs = json.loads(
                urllib.request.urlopen(f"http://localhost:{self.cdp.port}/json").read()
            )
            for tab in tabs:
                url = tab.get("url", "")
                if "webvpn." in url or ".vpn." in url:
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    self.vpn_domain = parsed.hostname or ""
                    sp(f"[DETECT] VPN domain: {self.vpn_domain}")
                    return self.vpn_domain
        except Exception:
            pass
        sp("[DETECT] Could not auto-detect VPN domain. Using raw EBSCO domain.")
        return ""

    def resolve_ebsco_domain(self) -> str:
        """
        Resolve the full EBSCO proxied domain.
        EBSCO via WebVPN typically rewrites to: research-ebsco-com-443.webvpn.xxx.edu.cn
        """
        if self.ebsco_domain:
            return self.ebsco_domain

        # If VPN domain is known, construct the proxied EBSCO URL
        if self.vpn_domain:
            # WebVPN typical pattern: replace dots and port
            self.ebsco_domain = f"research-ebsco-com-443.{self.vpn_domain}"
        else:
            # Try to detect from current page
            try:
                tabs = json.loads(
                    urllib.request.urlopen(f"http://localhost:{self.cdp.port}/json").read()
                )
                for tab in tabs:
                    url = tab.get("url", "")
                    if "ebsco" in url.lower() and "webvpn" in url.lower():
                        from urllib.parse import urlparse
                        parsed = urlparse(url)
                        self.ebsco_domain = parsed.hostname or ""
                        break
            except Exception:
                pass

            if not self.ebsco_domain:
                # Fallback: try a set of known patterns
                candidates = [
                    f"research-ebsco-com-443.{self.vpn_domain}" if self.vpn_domain else "",
                    "research-ebsco-com-443.webvpn.upc.edu.cn",
                ]
                for c in candidates:
                    if c and self._domain_accessible(c):
                        self.ebsco_domain = c
                        break

        if not self.ebsco_domain:
            self.ebsco_domain = "research-ebsco-com-443.webvpn.upc.edu.cn"
            sp(f"[WARN] Using default domain: {self.ebsco_domain}")

        sp(f"[DOMAIN] EBSCO: {self.ebsco_domain}")
        return self.ebsco_domain

    def _domain_accessible(self, domain: str) -> bool:
        """Quick check if a domain is reachable."""
        import socket
        try:
            socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
            return True
        except Exception:
            return False

    def navigate_to_ebsco(self):
        """Open EBSCO advanced search page via VPN in the current tab."""
        domain = self.resolve_ebsco_domain()
        url = f"https://{domain}/c/dmjzjj/search/advanced/filters"
        sp(f"[NAV] Opening EBSCO advanced search...")
        self.cdp.navigate(url)
        time.sleep(4)

    def check_vpn_login(self) -> bool:
        """Check if we're logged into VPN by looking at the page content."""
        for _ in range(30):
            time.sleep(2)
            title = self.cdp.evaluate("document.title") or ""
            body = self.cdp.evaluate("document.body ? document.body.innerText.substring(0,500) : ''") or ""

            if "sign_in" in (self.cdp.evaluate("window.location.href") or "").lower():
                sp("[VPN] VPN login page detected. Please log in manually in the Chrome window.")
                sp("[VPN] Waiting for you to complete login...")
                continue

            if "EBSCOhost" in title or "搜索" in body:
                sp(f"[VPN] VPN session active. EBSCO loaded.")
                return True

            if "webvpn" in (self.cdp.evaluate("window.location.href") or "").lower() and "sign_in" in body:
                sp("[VPN] VPN login required. Please log in manually.")
                sp("[VPN] Waiting...")

        sp("[VPN] Timeout: Could not verify VPN login.")
        return False

    def search(self, keyword: str, start_year: int, end_year: int):
        """
        Perform advanced search on EBSCO with peer-reviewed and date filters.
        """
        sp(f"[SRCH] Searching EBSCO for: {keyword} ({start_year}-{end_year})")

        # Navigate to advanced search
        self.navigate_to_ebsco()

        # Fill keyword in the first search textarea
        self.cdp.evaluate(
            "var ta=document.getElementById('search-autocomplete-1-input');"
            "if(ta){ta.focus();ta.value='';'ok'}else'no'"
        )
        self.cdp.send("Input.insertText", {"text": keyword})
        time.sleep(1)

        # Check "peer-reviewed" (学术（同行评审）期刊)
        self.cdp.evaluate(
            "var labels=Array.from(document.querySelectorAll('label'));"
            "var pr=labels.find(function(l){return l.textContent.trim()==='学术（同行评审）期刊'});"
            "if(pr){pr.click();'clicked'}else'no'"
        )

        # Select "last 10 years" (过去 10 年)
        self.cdp.evaluate(
            "var labels=Array.from(document.querySelectorAll('label'));"
            "var dt=labels.find(function(l){return l.textContent.trim()==='过去 10 年'});"
            "if(dt){dt.click();'clicked'}else'no'"
        )
        time.sleep(0.5)

        # Click search button
        self.cdp.evaluate(
            "var btns=Array.from(document.querySelectorAll('button'));"
            "var sb=btns.find(function(b){return(b.textContent||'').trim()==='搜索'});"
            "if(sb){sb.click();'clicked'}else'no'"
        )
        time.sleep(5)

    def get_article_list(self) -> list:
        """
        Extract article (id, title) from EBSCO search results.
        Returns list of dicts with 'id' and 'title'.
        """
        articles_json = self.cdp.evaluate(
            """
            var cards = document.querySelectorAll('[class*=search-result]');
            var articles = [];
            var seen = {};
            cards.forEach(function(c) {
                var link = c.querySelector('a[href*=\"search/details\"]');
                if (link && link.href) {
                    var m = link.href.match(/\\/details\\/([a-z0-9]+)/);
                    var title = (link.textContent || '').trim();
                    if (m && !seen[m[1]]) {
                        seen[m[1]] = true;
                        articles.push({id: m[1], title: title.substring(0, 120)});
                    }
                }
            });
            JSON.stringify(articles);
            """
        )

        articles = json.loads(articles_json) if articles_json else []
        sp(f"[LIST] Found {len(articles)} unique articles")
        return articles

    def get_pdf_url(self, record_id: str) -> str:
        """
        Call EBSCO's linkprocessor API (inside the browser, through VPN)
        to get the actual PDF download URL.
        """
        url = self.cdp.evaluate(
            f"""
            fetch('/linkprocessor/v2-pdf-full-text?recordId={record_id}&sourceRecordId={record_id}&profileIdentifier=dmjzjj&intent=view&type=pdfLink')
            .then(function(r) {{ return r.json(); }})
            .then(function(data) {{ return data.url || ''; }})
            .catch(function(e) {{ return ''; }});
            """,
            await_promise=True,
            timeout=20,
        )
        return url or ""

    def download_paper(self, pdf_url: str, filepath: str) -> bool:
        """
        Download a paper: navigate to PDF URL (through VPN), then use
        Page.printToPDF to capture the document.
        Returns True if successful.
        """
        # Configure download behavior
        self.cdp.send("Page.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": os.path.abspath(self.output_dir),
        })

        # Navigate to the PDF URL
        self.cdp.navigate(pdf_url)
        time.sleep(6)

        # Capture via printToPDF
        result = self.cdp.send("Page.printToPDF", {
            "printBackground": True,
            "preferCSSPageSize": True,
        })

        pdf_data = result.get("data", "")
        if not pdf_data or len(pdf_data) < 80000:
            return False

        pdf_bytes = base64.b64decode(pdf_data)
        with open(filepath, "wb") as f:
            f.write(pdf_bytes)
        return True

    def batch_download(self, articles: list, target_count: int) -> list:
        """
        Download papers from the article list sequentially.
        Skips papers where PDF URL is not available.
        Returns list of successfully downloaded file paths.
        """
        downloaded = []
        for i, article in enumerate(articles):
            if len(downloaded) >= target_count:
                break

            rec_id = article["id"]
            title = article.get("title", f"article_{rec_id}") or f"article_{rec_id}"
            safe_title = re.sub(r'[\\/*?:\"<>|]', "_", title)[:50].rstrip(". ")
            fname = f"{len(downloaded)+1:02d}_{safe_title}.pdf"
            fpath = os.path.join(self.output_dir, fname)

            sp(f"  [{len(downloaded)+1}/{target_count}] {title[:50]}...", end=" ", flush=True)

            # Navigate to detail page
            domain = self.resolve_ebsco_domain()
            self.cdp.navigate(
                f"https://{domain}/c/dmjzjj/search/details/{rec_id}"
            )
            time.sleep(3)

            # Get PDF URL via API
            pdf_url = self.get_pdf_url(rec_id)
            if not pdf_url:
                sp("no PDF available")
                continue

            # Download
            success = self.download_paper(pdf_url, fpath)
            if success:
                sz = os.path.getsize(fpath)
                downloaded.append({"file": fname, "title": title, "size_kb": round(sz / 1024)})
                sp(f"✓ {sz/1024:.0f}KB [{len(downloaded)}/{target_count}]")
            else:
                sp("✗ download failed (small or empty)")

            time.sleep(2)

        return downloaded


# ── Main ────────────────────────────────────────────────────────────────────
def main():
    raw_args = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ""
    params = parse_params(raw_args)

    # Interactive prompt for keyword if not provided
    if not params["keyword"]:
        sp("=" * 50)
        sp("EBSCO VPN Paper Download Tool")
        sp("=" * 50)
        params["keyword"] = input("Enter search keyword (e.g. FinTech): ").strip()
        if not params["keyword"]:
            sp("[ERROR] Keyword is required.")
            sys.exit(1)

    if not params["output_dir"]:
        params["output_dir"] = f"./ebsco_{params['keyword'].replace(' ', '_')[:20]}"

    sp(f"\n[CONFIG] Keyword: {params['keyword']}")
    sp(f"[CONFIG] Year range: {params['start_year']}-{params['end_year']}")
    sp(f"[CONFIG] Target count: {params['count']}")
    sp(f"[CONFIG] Output: {params['output_dir']}")
    sp(f"[CONFIG] VPN domain: {params['vpn_domain'] or '(auto-detect)'}")
    sp("")

    # Connect to Chrome
    try:
        cdp = ChromeCDP().connect()
    except Exception as e:
        sp(f"[ERROR] Cannot connect to Chrome: {e}")
        sp("  Make sure Chrome is running with:")
        sp('  --remote-debugging-port=9222 --remote-allow-origins=*')
        sys.exit(1)

    # Enable required CDP domains
    cdp.send("Page.enable")
    cdp.send("Runtime.enable")

    downloader = EBSCODownloader(cdp, params["output_dir"], params["vpn_domain"])
    downloader.detect_vpn_domain()

    # 1. Check VPN / navigate to EBSCO
    sp("\n[STEP 1] Checking VPN and navigating to EBSCO...")
    downloader.navigate_to_ebsco()
    if not downloader.check_vpn_login():
        sp("[WARN] VPN login status uncertain. Proceeding anyway...")

    # 2. Search
    sp("\n[STEP 2] Searching EBSCO...")
    downloader.search(params["keyword"], params["start_year"], params["end_year"])

    # 3. Get article list
    sp("\n[STEP 3] Extracting article list...")
    articles = downloader.get_article_list()
    if not articles:
        sp("[ERROR] No articles found. Try a different keyword.")
        cdp.close()
        sys.exit(1)

    for a in articles[:10]:
        sp(f"  [{a['id']}] {a['title'][:60]}")

    # 4. Download
    sp(f"\n[STEP 4] Downloading up to {params['count']} papers...")
    results = downloader.batch_download(articles, params["count"])

    # 5. Summary
    sp("\n" + "=" * 50)
    sp(f"[DONE] Downloaded {len(results)} papers to: {os.path.abspath(params['output_dir'])}")
    for r in results:
        sp(f"  {r['file']}  ({r['size_kb']} KB)")

    # Save metadata
    meta = {
        "keyword": params["keyword"],
        "year_range": f"{params['start_year']}-{params['end_year']}",
        "download_time": datetime.now(timezone.utc).isoformat(),
        "papers": results,
    }
    meta_path = os.path.join(params["output_dir"], "papers_list.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    sp(f"[META] Saved to: {meta_path}")

    cdp.close()


if __name__ == "__main__":
    main()
