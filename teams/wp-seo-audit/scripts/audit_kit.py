#!/usr/bin/env python3
"""
audit_kit.py — موتور جمع‌آوری شواهد سئو (تیم wp-seo-audit)

استفاده:
    python3 scripts/audit_kit.py https://example.ir --pages 25 --out reports/example.ir/evidence

خروجی:
    <out>/raw-kit.json   ← شواهد خام ماشین‌خوان (ورودی رسمی همه‌ی لِین‌ها)
    <out>/raw-kit.md     ← خلاصه‌ی خوانا برای انسان

تمام عملیات فقط‌خواندنی است (GET) و هیچ چیزی روی سایت هدف تغییر نمی‌دهد.
فقط کتابخانه‌ی استاندارد پایتون — بدون وابستگی.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone
from html.parser import HTMLParser

USER_AGENT = "WPSEOAuditKit/1.0 (+read-only SEO audit; contact: site owner)"
AI_CRAWLERS = [
    "GPTBot", "OAI-SearchBot", "ClaudeBot", "Claude-User", "Claude-SearchBot",
    "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot-Extended",
    "Bingbot", "Googlebot", "meta-externalagent", "Bytespider", "CCBot",
    "YouBot", "Diffbot", "Amazonbot", "anthropic-ai", "cohere-ai",
]
SEO_PLUGIN_SIGNATURES = {
    "yoast": "Yoast SEO",
    "wordpress-seo": "Yoast SEO",
    "rank-math": "Rank Math",
    "rank_math": "Rank Math",
    "aioseo": "All in One SEO",
    "all-in-one-seo-pack": "All in One SEO",
    "seopress": "SEOPress",
    "the-seo-framework": "The SEO Framework",
}
WCML_SIGNATURES = {
    "woocommerce": "WooCommerce",
    "sitepress-multilingual-cms": "WPML",
    "polylang": "Polylang",
    "translatepress": "TranslatePress",
}
CACHE_PLUGIN_SIGNATURES = {
    "wp-rocket": "WP Rocket",
    "w3-total-cache": "W3 Total Cache",
    "wp-super-cache": "WP Super Cache",
    "litespeed": "LiteSpeed Cache",
    "w3tc": "W3 Total Cache",
    "cache-enabler": "Cache Enabler",
    "breeze": "Breeze",
    "hummingbird": "Hummingbird",
}
PAGE_BUILDER_SIGNATURES = {
    "elementor": "Elementor",
    "wpbakery": "WPBakery",
    "js_composer": "WPBakery",
    "divi": "Divi",
    "beaver-builder": "Beaver Builder",
    "brizy": "Brizy",
    "fusion-builder": "Avada (Fusion)",
    "kadence-blocks": "Kadence Blocks",
    "stackable": "Stackable",
}
GENERIC_CDN_HEADERS = ("cf-ray", "x-ar-request-id", "x-cache", "x-vinahost", "x-proxy-cache", "x-litespeed-cache")


class PageParser(HTMLParser):
    """استخراج عناصر سئو از یک صفحه."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self.meta: dict[str, str] = {}
        self.link: dict[str, str] = {}
        self.headings: dict[str, list[str]] = {}
        self._current_heading: tuple[str, list[str]] | None = None
        self.images_total = 0
        self.images_no_alt = 0
        self.images_lazy = 0
        self.images_no_size = 0
        self.jsonld_types: list[str] = []
        self._in_jsonld = False
        self._jsonld_buf: list[str] = []
        self.text_chars = 0
        self._skip_depth = 0
        self.links_internal = 0
        self.links_external = 0
        self.base_host: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = a.get("name") or a.get("property") or a.get("http-equiv")
            if key:
                self.meta[key.lower()] = a.get("content", "")
        elif tag == "link":
            rel = a.get("rel", "").lower()
            if rel in ("canonical", "alternate"):
                self.link.setdefault(rel + ":" + a.get("hreflang", "*"), a.get("href", ""))
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._current_heading = (tag, [])
        elif tag == "img":
            self.images_total += 1
            if not a.get("alt", "").strip():
                self.images_no_alt += 1
            if (a.get("loading") or "").lower() == "lazy":
                self.images_lazy += 1
            if "width" not in a or "height" not in a:
                self.images_no_size += 1
        elif tag == "script" and "application/ld+json" in (a.get("type") or "").lower():
            self._in_jsonld = True
            self._jsonld_buf = []
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                host = urllib.parse.urlparse(href).netloc.lower().removeprefix("www.")
                if self.base_host and host == self.base_host:
                    self.links_internal += 1
                else:
                    self.links_external += 1
            elif href.startswith(("/", "#")) and not href.startswith("//"):
                if not href.startswith("#"):
                    self.links_internal += 1
        elif tag in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6") and self._current_heading:
            kind, buf = self._current_heading
            self.headings.setdefault(kind, []).append(" ".join("".join(buf).split()))
            self._current_heading = None
        elif tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self._extract_jsonld_types("".join(self._jsonld_buf))
        elif tag in ("script", "style", "noscript") and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_jsonld:
            self._jsonld_buf.append(data)
            return
        if self._current_heading is not None:
            self._current_heading[1].append(data)
        if not self._skip_depth:
            self.text_chars += len(data.strip())

    def _extract_jsonld_types(self, raw: str) -> None:
        try:
            obj = json.loads(raw)
        except Exception:
            return
        found: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                t = node.get("@type")
                if isinstance(t, str):
                    found.append(t)
                elif isinstance(t, list):
                    found.extend(x for x in t if isinstance(x, str))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(obj)
        self.jsonld_types.extend(found)


def _mk_request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})


def _context() -> ssl.SSLContext:
    return ssl.create_default_context()


def fetch(url: str, timeout: float, insecure_fallback: bool = True) -> dict:
    """GET با ثبت زنجیره‌ی ریدایرکت، TTFB و وضعیت TLS."""
    started = time.monotonic()
    chain = [url]
    tls_verify_failed = False

    def attempt(target: str, verify: bool) -> urllib.request.OpenerDirector:
        ctx = _context() if verify else ssl._create_unverified_context()
        return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))

    verify = True
    try:
        opener = attempt(url, verify)
        resp = opener.open(_mk_request(url), timeout=timeout)
    except urllib.error.HTTPError as e:
        resp = e  # type: ignore[assignment]
    except ssl.SSLCertVerificationError:
        tls_verify_failed = True
        verify = False
        if not insecure_fallback:
            return {"url": url, "ok": False, "error": "ssl_verification_failed", "chain": chain}
        try:
            opener = attempt(url, False)
            resp = opener.open(_mk_request(url), timeout=timeout)
        except urllib.error.HTTPError as e:
            resp = e  # type: ignore[assignment]
        except Exception as e:
            return {"url": url, "ok": False, "error": f"{type(e).__name__}: {e}", "chain": chain}
    except Exception as e:
        return {"url": url, "ok": False, "error": f"{type(e).__name__}: {e}", "chain": chain}

    ttfb_ms = round((time.monotonic() - started) * 1000)
    final_url = resp.geturl()
    if final_url != url:
        # زنجیره‌ی ریدایرکت را با HEAD-like بازسازی می‌کنیم
        chain = _redirect_chain(url, timeout)
    body = b""
    if hasattr(resp, "read"):
        try:
            body = resp.read(2_000_000)
        except Exception:
            body = b""
    headers = {k.lower(): v for k, v in (resp.headers or {}).items()}
    return {
        "url": url,
        "ok": True,
        "status": getattr(resp, "code", getattr(resp, "status", None)),
        "final_url": final_url,
        "redirected": final_url != url,
        "redirect_chain": chain,
        "ttfb_ms": ttfb_ms,
        "headers": headers,
        "body": body.decode("utf-8", errors="replace"),
        "tls_verify_failed": tls_verify_failed,
    }


def _redirect_chain(url: str, timeout: float) -> list[str]:
    chain = [url]
    seen = {url}
    current = url
    for _ in range(10):
        try:
            opener = urllib.request.build_opener(_NoRedirect())
            resp = opener.open(_mk_request(current), timeout=timeout)
            break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            chain.append(str(e.code))
            if not loc:
                break
            nxt = urllib.parse.urljoin(current, loc)
            if nxt in seen:
                chain.append("(loop)")
                break
            seen.add(nxt)
            chain.append(nxt)
            current = nxt
        except Exception as e:
            chain.append(f"(error: {type(e).__name__})")
            break
    return chain


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def analyze_html(res: dict) -> dict:
    """تحلیل HTML یک پاسخ fetch به خروجی سئو."""
    body = res.get("body") or ""
    parser = PageParser()
    parser.base_host = urllib.parse.urlparse(res.get("final_url") or res.get("url") or "").netloc.lower().removeprefix("www.")
    try:
        parser.feed(body)
    except Exception:
        pass
    html_lower = body.lower()
    out: dict = {
        "status": res.get("status"),
        "final_url": res.get("final_url"),
        "redirected": res.get("redirected", False),
        "redirect_chain": res.get("redirect_chain", []),
        "ttfb_ms": res.get("ttfb_ms"),
        "tls_verify_failed": res.get("tls_verify_failed", False),
        "title": parser.title.strip(),
        "meta_description": parser.meta.get("description", ""),
        "robots_meta": parser.meta.get("robots", ""),
        "viewport": parser.meta.get("viewport", ""),
        "generator": parser.meta.get("generator", ""),
        "canonical": parser.link.get("canonical:*", ""),
        "hreflang": {k.split(":", 1)[1]: v for k, v in parser.link.items() if k.startswith("alternate:")},
        "og_tags": {k: v for k, v in parser.meta.items() if k.startswith("og:")},
        "lang_attr": (re.search(r'<html[^>]*\blang="([^"]+)"', body[:4000], re.I) or [None, ""])[1] if re.search(r'<html[^>]*\blang="([^"]+)"', body[:4000], re.I) else "",
        "charset": (re.search(r'charset=["\']?([\w-]+)', body[:4000], re.I) or [None, ""])[1],
        "h1_count": len(parser.headings.get("h1", [])),
        "h1_texts": parser.headings.get("h1", [])[:5],
        "h2_count": len(parser.headings.get("h2", [])),
        "h3_count": len(parser.headings.get("h3", [])),
        "headings_outline": {k: v[:8] for k, v in sorted(parser.headings.items())},
        "images_total": parser.images_total,
        "images_no_alt": parser.images_no_alt,
        "images_lazy": parser.images_lazy,
        "images_no_size": parser.images_no_size,
        "links_internal": parser.links_internal,
        "links_external": parser.links_external,
        "jsonld_types": sorted(set(parser.jsonld_types)),
        "text_chars": parser.text_chars,
    }
    # اثر انگشت وردپرس
    wp = {"is_wordpress": False, "theme": "", "plugins": [], "seo_plugin": "", "cache_plugin": "", "page_builder": "", "extras": []}
    if "wp-content" in html_lower or "wp-includes" in html_lower:
        wp["is_wordpress"] = True
    themes = sorted(set(re.findall(r"wp-content/themes/([a-z0-9_\-\.\s\[\]\(\)]+?)/", html_lower)))
    wp["theme"] = themes[0].strip() if themes else ""
    plugins = sorted(set(re.findall(r"wp-content/plugins/([a-z0-9_\-\.\s\[\]\(\)]+?)/", html_lower)))
    wp["plugins"] = plugins[:40]
    for sig, name in SEO_PLUGIN_SIGNATURES.items():
        if sig in html_lower:
            wp["seo_plugin"] = name
            break
    for sig, name in CACHE_PLUGIN_SIGNATURES.items():
        if sig in html_lower:
            wp["cache_plugin"] = name
            break
    for sig, name in PAGE_BUILDER_SIGNATURES.items():
        if sig in html_lower:
            wp["page_builder"] = name
            break
    for sig, name in WCML_SIGNATURES.items():
        if sig in html_lower:
            wp["extras"].append(name)
    out["wordpress"] = wp
    out["server_header"] = (res.get("headers") or {}).get("server", "")
    out["cache_control"] = (res.get("headers") or {}).get("cache-control", "")
    out["content_encoding"] = (res.get("headers") or {}).get("content-encoding", "")
    out["cdn_hint"] = next((h for h in GENERIC_CDN_HEADERS if h in (res.get("headers") or {})), "")
    out["hsts"] = "strict-transport-security" in (res.get("headers") or {})
    return out


def check_robots(base: str, timeout: float) -> dict:
    res = fetch(base + "robots.txt", timeout)
    out: dict = {"exists": False, "sitemap_lines": [], "rules": {}, "ai_crawlers": {}}
    if not res.get("ok") or res.get("status") != 200:
        out["status"] = res.get("status") or res.get("error")
        return out
    out["exists"] = True
    body = res.get("body") or ""
    out["sitemap_lines"] = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", body)
    blocks: OrderedDict[str, list[str]] = OrderedDict()
    agents: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"(?i)user-agent:\s*(\S+)", line)
        if m:
            agents = [m.group(1)]
            continue
        m = re.match(r"(?i)(disallow|allow):\s*(.*)", line)
        if m:
            for ag in agents:
                blocks.setdefault(ag.lower(), []).append(f"{m.group(1).lower()}:{m.group(2).strip()}")
    out["rules"] = {k: v[:20] for k, v in blocks.items() if v}
    for bot in AI_CRAWLERS:
        rules = blocks.get(bot.lower())
        if rules is None:
            out["ai_crawlers"][bot] = "not_mentioned"
        elif any(r.startswith("disallow:/") or r == "disallow: /" for r in rules) and any(r.rstrip() in ("disallow:/", "disallow: /") for r in rules):
            out["ai_crawlers"][bot] = "blocked_all"
        else:
            out["ai_crawlers"][bot] = "restricted"
    return out


def check_sitemap(base: str, timeout: float) -> dict:
    candidates = ["sitemap.xml", "sitemap_index.xml", "wp-sitemap.xml", "sitemap.xml?format=standard"]
    out: dict = {"found": "", "url_count": 0, "child_sitemaps": 0, "samples": [], "status": None, "error": ""}
    for cand in candidates:
        res = fetch(base + cand, timeout)
        if res.get("ok") and res.get("status") == 200 and "<loc>" in (res.get("body") or ""):
            body = res.get("body") or ""
            out["found"] = base + cand
            out["status"] = 200
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", body)
            if "<sitemapindex" in body.lower():
                out["child_sitemaps"] = len(locs)
            else:
                out["url_count"] = len(locs)
                out["samples"] = locs[:10]
            break
        if res.get("ok"):
            out["status"] = res.get("status")
    if not out["found"]:
        out["error"] = "no sitemap found at common paths"
    return out


def check_llms_txt(base: str, timeout: float) -> dict:
    res = fetch(base + "llms.txt", timeout)
    ok = res.get("ok") and res.get("status") == 200
    return {"exists": ok, "status": res.get("status"), "size": len(res.get("body") or "") if ok else 0}


def wp_probes(base: str, timeout: float) -> dict:
    """پروب‌های read-only وردپرس (GETهای تکی، غیرمخرب)."""
    probes = {
        "xmlrpc": "xmlrpc.php",
        "rest_users": "wp-json/wp/v2/users",
        "readme": "readme.html",
        "login": "wp-login.php",
        "search_index": "?s=audit+probe",
        "author_enum": "?author=1",
        "attachment": "?attachment_id=1",
    }
    out: dict = {}
    for name, path in probes.items():
        res = fetch(base + path, timeout)
        a: dict = {"status": res.get("status") or res.get("error")}
        if res.get("ok") and res.get("status") == 200:
            a.update(analyze_html(res))
            a.pop("headings_outline", None)
            a.pop("h1_texts", None)
        out[name] = a
        time.sleep(0.2)
    return out


def sample_pages(base: str, sitemap: dict, limit: int, timeout: float, delay: float) -> list[dict]:
    urls: list[str] = []
    if sitemap.get("found"):
        res = fetch(sitemap["found"], timeout)
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", res.get("body") or "")
        if sitemap.get("child_sitemaps"):
            for child in locs[:6]:
                r2 = fetch(child, timeout)
                urls.extend(re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r2.get("body") or "")[:limit])
        else:
            urls = locs
    pages: list[dict] = []
    seen: set[str] = set()
    for u in urls:
        if len(pages) >= limit:
            break
        u = u.strip().rstrip("/")
        if not u or u in seen:
            continue
        seen.add(u)
        res = fetch(u + "/", timeout) if not u.endswith((".jpg", ".png", ".pdf", ".xml")) else {"ok": False}
        rec: dict = {"url": u}
        if res.get("ok"):
            rec.update(analyze_html(res))
            rec.pop("headings_outline", None)
        else:
            rec["error"] = res.get("error") or res.get("status")
        pages.append(rec)
        time.sleep(delay)
    return pages


def summarize(pages: list[dict]) -> dict:
    def stat(key: str) -> dict:
        vals = [p.get(key) for p in pages if isinstance(p.get(key), (int, float, str)) and p.get(key) != ""]
        return {"count": len(vals)}

    titles = [p.get("title", "") for p in pages]
    descs = [p.get("meta_description", "") for p in pages]
    h1s = [p.get("h1_count", 0) for p in pages if isinstance(p.get("h1_count"), int)]
    dup_titles = sorted({t for t in titles if t and titles.count(t) > 1})
    dup_descs = sorted({d for d in descs if d and descs.count(d) > 1})
    return {
        "pages_fetched": len(pages),
        "statuses": stat("status"),
        "noindex_pages": [p["url"] for p in pages if "noindex" in (p.get("robots_meta") or "").lower()],
        "canonical_mismatch": [p["url"] for p in pages if p.get("canonical") and p.get("final_url") and _norm(p["canonical"]) != _norm(p["final_url"])],
        "h1_zero": [p["url"] for p in pages if p.get("h1_count") == 0],
        "h1_multi": [p["url"] for p in pages if (p.get("h1_count") or 0) > 1],
        "title_missing": [p["url"] for p in pages if not (p.get("title") or "").strip()],
        "title_len_issues": [p["url"] for p in pages if 0 < len((p.get("title") or "")) < 15 or len((p.get("title") or "")) > 65],
        "desc_missing": [p["url"] for p in pages if not (p.get("meta_description") or "").strip()],
        "desc_len_issues": [p["url"] for p in pages if 0 < len((p.get("meta_description") or "")) < 70 or len((p.get("meta_description") or "")) > 165],
        "duplicate_titles": dup_titles,
        "duplicate_descriptions": dup_descs[:10],
        "thin_pages": [p["url"] for p in pages if (p.get("text_chars") or 0) < 800],
        "images_no_alt_total": sum(p.get("images_no_alt") or 0 for p in pages),
        "images_no_size_total": sum(p.get("images_no_size") or 0 for p in pages),
        "images_lazy_total": sum(p.get("images_lazy") or 0 for p in pages),
        "ttfb_ms_max": max([p.get("ttfb_ms") or 0 for p in pages], default=0),
        "ttfb_ms_over_800": [p["url"] for p in pages if (p.get("ttfb_ms") or 0) > 800],
        "jsonld_pages_missing": [p["url"] for p in pages if not p.get("jsonld_types")],
        "jsonld_types_seen": sorted({t for p in pages for t in p.get("jsonld_types", [])}),
        "redirected_pages": [p["url"] for p in pages if p.get("redirected")],
        "error_pages": [p["url"] for p in pages if p.get("error")],
        "h1_zero_count": sum(1 for h in h1s if h == 0),
        "h1_multi_count": sum(1 for h in h1s if h > 1),
        "avg_text_chars": round(sum(p.get("text_chars") or 0 for p in pages) / max(len(pages), 1)),
    }


def _norm(u: str) -> str:
    u = (u or "").strip().lower()
    u = urllib.parse.urlparse(u)
    host = u.netloc.removeprefix("www.")
    return host.rstrip("/") + u.path.rstrip("/")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="WP SEO evidence collector (read-only)")
    ap.add_argument("url", help="site URL, e.g. https://example.ir")
    ap.add_argument("--pages", type=int, default=25, help="sample size from sitemap (default 25)")
    ap.add_argument("--timeout", type=float, default=15.0, help="per-request timeout seconds")
    ap.add_argument("--delay", type=float, default=0.5, help="delay between page fetches (seconds)")
    ap.add_argument("--out", default=None, help="output dir (default: evidence/)")
    ap.add_argument("--no-probes", action="store_true", help="skip WP security/SEO probes")
    args = ap.parse_args(argv)

    url = args.url.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}/"
    host = parsed.netloc.removeprefix("www.")
    outdir = args.out or f"reports/{host}/evidence"
    import pathlib

    pathlib.Path(outdir).mkdir(parents=True, exist_ok=True)

    print(f"[*] target: {base}  (read-only)")
    kit: dict = {
        "meta": {
            "tool": "audit_kit.py",
            "version": "1.0",
            "user_agent": USER_AGENT,
            "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "target": base,
            "sample_size": args.pages,
        },
        "homepage": {},
        "robots": {},
        "sitemap": {},
        "llms_txt": {},
        "wp_probes": {},
        "pages": [],
        "summary": {},
    }

    print("[*] homepage …")
    hp = fetch(base, args.timeout)
    kit["homepage"] = analyze_html(hp) if hp.get("ok") else {"ok": False, "error": hp.get("error")}

    print("[*] robots.txt …")
    kit["robots"] = check_robots(base, args.timeout)
    print(f"    robots exists={kit['robots'].get('exists')} sitemap_lines={len(kit['robots'].get('sitemap_lines', []))}")

    print("[*] sitemap …")
    kit["sitemap"] = check_sitemap(base, args.timeout)
    print(f"    found={kit['sitemap'].get('found') or '-'} urls={kit['sitemap'].get('url_count')}")

    print("[*] llms.txt …")
    kit["llms_txt"] = check_llms_txt(base, args.timeout)

    if not args.no_probes:
        print("[*] wp probes (read-only GETs) …")
        kit["wp_probes"] = wp_probes(base, args.timeout)

    print(f"[*] sampling up to {args.pages} pages …")
    kit["pages"] = sample_pages(base, kit["sitemap"], args.pages, args.timeout, args.delay)
    kit["summary"] = summarize(kit["pages"])
    kit["meta"]["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    json_path = f"{outdir}/raw-kit.json"
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(kit, fh, ensure_ascii=False, indent=2)
    print(f"[+] wrote {json_path}")

    md_path = f"{outdir}/raw-kit.md"
    with open(md_path, "w", encoding="utf-8") as fh:
        w = kit["wordpress_home"] = kit["homepage"].get("wordpress", {}) if kit["homepage"] else {}
        s = kit["summary"]
        fh.write(f"# شواهد خام audit_kit — {base}\n\n")
        fh.write(f"- تاریخ: {kit['meta']['started_utc']}\n")
        fh.write(f"- وردپرس: {'بله' if w.get('is_wordpress') else 'نامشخص/خیر'} · قالب: `{w.get('theme') or '?'}` · سازنده: {w.get('page_builder') or '—'}\n")
        fh.write(f"- افزونه‌ی سئو: {w.get('seo_plugin') or '—'} · کش: {w.get('cache_plugin') or '—'} · افزونه‌ها: {len(w.get('plugins', []))} عدد\n")
        fh.write(f"- robots: {'هست' if kit['robots'].get('exists') else 'ندارد'} · sitemap: {kit['sitemap'].get('found') or 'پیدا نشد'} ({kit['sitemap'].get('url_count')} URL، {kit['sitemap'].get('child_sitemaps')} child)\n")
        fh.write(f"- llms.txt: {'هست' if kit['llms_txt'].get('exists') else 'ندارد'}\n")
        ai = kit["robots"].get("ai_crawlers", {})
        blocked = [b for b, v in ai.items() if v == "blocked_all"]
        fh.write(f"- ربات‌های AI مسدودشده: {', '.join(blocked) or 'هیچ (از روی robots.txt)'}\n\n")
        fh.write(f"## خلاصه‌ی نمونه‌گیری ({s.get('pages_fetched')} صفحه)\n\n")
        for label, key in [
            ("بدون title", "title_missing"), ("طول title خارج از محدوده", "title_len_issues"),
            ("بدون meta description", "desc_missing"), ("طول desc خارج از محدوده", "desc_len_issues"),
            ("H1 صفر", "h1_zero"), ("چند H1", "h1_multi"), ("noindex", "noindex_pages"),
            ("canonical ناهماهنگ", "canonical_mismatch"), ("صفحات نازک (<800 کاراکتر)", "thin_pages"),
            ("بدون JSON-LD", "jsonld_pages_missing"), ("TTFB > 800ms", "ttfb_ms_over_800"),
            ("خطا در واکشی", "error_pages"), ("ریدایرکت‌شده", "redirected_pages"),
        ]:
            v = s.get(key, [])
            fh.write(f"- {label}: {len(v)}{(' — مثال: ' + '; '.join(v[:3])) if v else ''}\n")
        fh.write(f"- title تکراری: {len(s.get('duplicate_titles', []))} · desc تکراری: {len(s.get('duplicate_descriptions', []))}\n")
        fh.write(f"- تصاویر بدون alt: {s.get('images_no_alt_total')} · بدون width/height: {s.get('images_no_size_total')}\n")
        fh.write(f"- میانگین طول متن: {s.get('avg_text_chars')} کاراکتر · بیشترین TTFB: {s.get('ttfb_ms_max')}ms\n")
        fh.write(f"- نوع‌های JSON-LD دیده‌شده: {', '.join(s.get('jsonld_types_seen', [])) or 'هیچ'}\n")
        probes = kit.get("wp_probes", {})
        if probes:
            fh.write("\n## پروب‌های وردپرس\n\n")
            for name, p in probes.items():
                st = p.get("status")
                extra = ""
                if name == "rest_users" and st == 200:
                    extra = " ← REST users عمومی است"
                if name == "author_enum" and p.get("redirected"):
                    extra = " ← /author/ leak"
                if name == "search_index" and st == 200 and "noindex" not in (p.get("robots_meta") or "").lower():
                    extra = " ← نتایج جستجو بدون noindex"
                fh.write(f"- {name}: {st}{extra}\n")
    print(f"[+] wrote {md_path}")
    print("[✓] done — شواهد خام آماده‌ی لِین‌هاست.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
