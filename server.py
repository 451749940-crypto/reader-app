"""Reader app — static file server + backend proxy + search."""
from flask import Flask, request, jsonify, send_file, Response
from bs4 import BeautifulSoup
import trafilatura
import requests
import re
from urllib.parse import urljoin, urlparse, quote
import os
import json

app = Flask(__name__, static_folder=".")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 12; Pixel 6) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

DESKTOP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# ============ Static files ============

@app.route("/")
def index():
    return send_file("index.html")

@app.route("/<path:path>")
def static_files(path):
    if os.path.isfile(path):
        return send_file(path)
    return send_file("index.html")


# ============ Proxy fetch ============

NEXT_LINK_RX = re.compile(
    r"下一章|下一节|下一頁|下一[页頁回]|后一章|next chapter|→|▶|»|›|\bnext\b",
    re.IGNORECASE,
)
PREV_LINK_RX = re.compile(
    r"上一章|上一节|上一頁|上一[页頁回]|前一章|prev|←|◀|«|‹|\bprev\b",
    re.IGNORECASE,
)


def find_chapter_links(html, current_url):
    """Extract prev/next chapter URLs from HTML."""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return None, None

    prev_url = None
    next_url = None
    prev_score = -1
    next_score = -1

    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        text = (a.get_text(strip=True) or "")
        if not href or not text or href.startswith("javascript:") or href == "#":
            continue
        cls_id = " ".join(a.get("class", [])) + " " + (a.get("id") or "")
        score = 0

        if NEXT_LINK_RX.search(text):
            score = 3 if len(text) <= 8 else 2
        elif PREV_LINK_RX.search(text):
            score = 3 if len(text) <= 8 else 2
        if "next" in cls_id.lower():
            score = max(score, 1)
        if "prev" in cls_id.lower():
            score = max(score, 1)
        if score <= 0:
            continue

        full_url = urljoin(current_url, href)
        if full_url == current_url:
            continue

        if NEXT_LINK_RX.search(text) or "next" in cls_id.lower():
            if score > next_score:
                next_score = score
                next_url = full_url
        else:
            if score > prev_score:
                prev_score = score
                prev_url = full_url

    return prev_url, next_url

@app.route("/fetch", methods=["POST"])
def fetch():
    data = request.get_json()
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "请输入网址"}), 400

    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.encoding = resp.apparent_encoding or "utf-8"
        downloaded = resp.text
    except Exception:
        return jsonify({"error": "无法访问该网址"}), 400

    text = trafilatura.extract(downloaded, output_format="txt")
    if text is None:
        return jsonify({"error": "未能提取到正文内容"}), 400

    page_title = ""
    try:
        from trafilatura.metadata import extract_metadata
        meta = extract_metadata(downloaded)
        page_title = meta.title or ""
    except Exception:
        pass
    if not page_title:
        m = re.search(r"<title>(.*?)</title>", downloaded, re.IGNORECASE)
        if m:
            page_title = m.group(1).strip()

    prev_url, next_url = find_chapter_links(downloaded, url)

    return jsonify({
        "title": page_title or "无标题",
        "text": text.strip(),
        "url": url,
        "prev_url": prev_url,
        "next_url": next_url,
    })


# ============ Search ============

def _safe_text(html_bytes):
    """Decode HTML bytes with encoding detection."""
    # 1. Check meta charset tag in HTML
    m = re.search(rb"""charset[="\s]+([a-zA-Z0-9_-]+)""", html_bytes[:2000])
    if m:
        try:
            return html_bytes.decode(m.group(1).decode("ascii"))
        except (UnicodeDecodeError, LookupError):
            pass
    # 2. Try common encodings for Chinese sites (before utf-8)
    for enc in ["gb18030", "gbk", "gb2312"]:
        try:
            return html_bytes.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    # 3. UTF-8 last (GBK bytes often decode as valid but wrong UTF-8)
    return html_bytes.decode("utf-8", errors="replace")


def search_883zw(query):
    """Search 883zw.com — priority novel source. Handles CAPTCHA."""
    def _do_search(q):
        sess = requests.Session()
        resp = sess.post("https://www.883zw.com/soso/",
                         data={"searchkey": q},
                         headers=DESKTOP_HEADERS, timeout=10)
        m = re.search(r"modal-code\">(\d+)<", resp.text)
        if not m:
            return []
        code = m.group(1)
        resp = sess.post("https://www.883zw.com/soso/",
                         data={"searchkey": q, "verifycode": code},
                         headers=DESKTOP_HEADERS, timeout=10)
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for item in soup.select(".item"):
            a = item.select_one("dt a, a[title]")
            if not a:
                continue
            title = (a.get("title") or a.get_text(strip=True)).strip()
            href = (a.get("href") or "").strip()
            if not title or not href or "/book/" not in href or len(title) < 2:
                continue
            full_url = urljoin("https://www.883zw.com", href)
            desc_el = item.select_one(".desc, dd, p")
            snippet = desc_el.get_text(strip=True)[:150] if desc_el else ""
            out.append({"title": title, "url": full_url, "snippet": snippet})
        return out

    def _any_match(rs, q):
        ql = q.lower()
        for r in rs:
            tl = r["title"].lower()
            if ql in tl:
                return True
            for i in range(len(ql) - 1):
                if ql[i:i+2] in tl:
                    return True
        return False

    results = []
    try:
        results = _do_search(query)
        # Filter: only keep results that match the query
        if _any_match(results, query):
            results = [r for r in results if _any_match([r], query)]
        else:
            results = []

        # If no matching results, try variations with Chinese punctuation
        if not results and len(query) >= 4:
            seen = set()
            variations = []
            for pos in [2, 3, 4]:
                for sep in ["，", "、"]:
                    v = query[:pos] + sep + query[pos:]
                    if v != query:
                        variations.append(v)
            mid = len(query) // 2
            variations.append(query[mid:])

            for v in variations[:6]:
                more = _do_search(v)
                # Only keep variation results that match the original query
                matching = [r for r in more if _any_match([r], query)]
                for r in matching:
                    if r["url"] not in seen:
                        seen.add(r["url"])
                        results.append(r)
                # If we found matching results, stop trying more variations
                if matching:
                    break
    except Exception:
        pass
    return results


def search_biquge(query):
    """Search biquge.tv — a popular Chinese novel aggregator."""
    url = "https://www.biquge.tv/index.php?s=/web/search&keyword=" + quote(query)
    resp = requests.get(url, headers=HEADERS, timeout=10)
    html = _safe_text(resp.content)
    soup = BeautifulSoup(html, "html.parser")
    results = []
    q_lower = query.lower()
    for dt in soup.select("dt"):
        a = dt.select_one("a")
        if not a:
            continue
        title = a.get_text(strip=True)
        href = a.get("href", "")
        if not title or not href or len(title) < 2:
            continue
        dd = dt.find_next_sibling("dd")
        snippet = dd.get_text(strip=True)[:120] if dd else ""
        # Only include results whose title or snippet mention the query
        if q_lower not in title.lower() and q_lower not in snippet.lower():
            continue
        results.append({"title": title, "url": href, "snippet": snippet})
    return results


def search_bing(query):
    """Search Bing for novel chapter listings (desktop UA for correct HTML)."""
    url = f"https://www.bing.com/search?q={quote(query + ' 小说 在线阅读')}&setlang=zh-Hans"
    resp = requests.get(url, headers=DESKTOP_HEADERS, timeout=10)
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    results = []
    seen = set()
    skip = [
        "baike.", "zhidao.", "zhihu.com", "wikipedia.", "youtube.", "douyin.",
        "hanyuguoxue.com", "hgcha.com", "gxdq.com", "zdic.net", "zidian.",
        "cidian.", "dict.", "fanyi.", "iciba.", "qidian.com", "bilibili.",
        "ixigua.", "xiaohongshu.", "weibo.", "douban.", "imdb.",
        "minecraft.", "mc.163.com", "xinhanyu.com", "newton.com.tw",
    ]
    novel_kw = ["小说", "章", "閱讀", "阅读", "全文", "连载", "最新章节", "完本", "txt"]
    for li in soup.select("li.b_algo"):
        best_a, best_text = None, ""
        for a in li.select("a[href]"):
            text = a.get_text(strip=True)
            if 4 <= len(text) <= 80 and len(text) > len(best_text):
                best_a, best_text = a, text
        if not best_a:
            continue
        href = best_a.get("href", "")
        if any(d in href for d in skip) or href in seen:
            continue
        # Clean malformed titles like "qq.comhttps://..."
        title = best_text
        if "http" in title:
            m = re.match(r"^(?:[\w.-]+)?(https?://.+)", title)
            if m:
                title = m.group(1)
        # Skip results whose title+snippet have no novel-related keywords
        p = li.select_one(".b_caption p, .b_lineclamp2, .b_algoSlug")
        snippet = p.get_text(strip=True)[:200] if p else ""
        combined = title + snippet
        if not any(kw in combined for kw in novel_kw):
            continue
        seen.add(href)
        results.append({"title": title, "url": href, "snippet": snippet})
    return results


def search_sogou(query):
    """Search Sogou — best Chinese search engine for novel queries."""
    url = f"https://www.sogou.com/web?query={quote(query + ' 小说')}"
    resp = requests.get(url, headers=DESKTOP_HEADERS, timeout=10)
    html = resp.content.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    results = []
    seen = set()
    skip = [
        "baike.", "zhidao.", "zhihu.com", "wikipedia.", "youtube.", "douyin.",
        "zidian.", "cidian.", "dict.", "hanyuguoxue.", "hgcha.", "gxdq.",
        "bilibili.", "ixigua.", "xiaohongshu.", "weibo.", "douban.",
        "minecraft.", "mc.163.com", "xinhanyu.com",
    ]
    for vr in soup.select(".vrwrap, .rb"):
        # Get title: prefer h3, fall back to longest <a>
        h3 = vr.select_one("h3")
        if h3:
            title = h3.get_text(strip=True)
        else:
            title = ""
            for a in vr.select("a[href]"):
                t = a.get_text(strip=True)
                if 4 <= len(t) <= 100 and len(t) > len(title):
                    title = t
        if not title or len(title) < 4:
            continue
        # Get URL: prefer /link?url=... redirects, then direct URLs
        href = ""
        for a in vr.select("a[href]"):
            h = a.get("href", "")
            if h.startswith("/link?url="):
                href = "https://www.sogou.com" + h
                break
        if not href:
            for a in vr.select("a[href]"):
                h = a.get("href", "")
                if h.startswith("http") and not any(d in h for d in skip):
                    href = h
                    break
        if not href or any(d in href for d in skip) or href in seen:
            continue
        # Get snippet
        snippet = ""
        for sel in [".space-txt", ".str-text", ".str_info", ".star-wiki", "p"]:
            el = vr.select_one(sel)
            if el:
                snippet = el.get_text(strip=True)[:200]
                break
        if not snippet:
            snippet = vr.get_text(strip=True)[len(title):][:200]
        seen.add(href)
        results.append({"title": title, "url": href, "snippet": snippet})
    return results


def _normalize_catalog_url(url):
    """Transform known URL patterns to their catalog pages."""
    # QQ reader page → catalog page
    m = re.search(r"novel\.html5\.qq\.com/reader/\?bookid=(\d+)", url)
    if m:
        return f"http://book.qq.com/book-chapter/{m.group(1)}"
    if "book.qidian.com/info/" in url:
        return url
    return url


def _find_catalog_link(html, base_url):
    """Try to find a catalog/chapter-list link from a book info page."""
    soup = BeautifulSoup(html, "html.parser")
    catalog_kw = ["目录", "章节列表", "章节目录", "全文阅读", "开始阅读", "在线阅读",
                  "catalog", "chapter", "chapters", "index", "all"]
    for a in soup.select("a[href]"):
        text = a.get_text(strip=True)
        href = (a.get("href") or "").strip()
        if not href or href.startswith("javascript:") or href == "#":
            continue
        if any(kw in text for kw in catalog_kw) or any(kw in href.lower() for kw in ["catalog", "chapter", "index", "all"]):
            return urljoin(base_url, href)
    return None


def _resolve_sogou_redirect(sogou_url):
    """Resolve a Sogou /link?url=... redirect to the real URL."""
    try:
        resp = requests.get(sogou_url, headers=DESKTOP_HEADERS, timeout=8, allow_redirects=True)
        # Sogou uses JS redirect: window.location.replace("...")
        m = re.search(r"""location\.replace\(["']([^"']+)["']\)""", resp.text)
        if m:
            return m.group(1)
        # Also try meta refresh
        m = re.search(r"""URL=['"]([^'"]+)['"]""", resp.text)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def search_direct(query):
    """Search via multiple sources and merge results."""
    all_results = []
    seen = set()
    q_lower = query.lower()
    for searcher in [search_883zw, search_biquge, search_sogou, search_bing]:
        try:
            for r in searcher(query):
                if r["url"] not in seen:
                    seen.add(r["url"])
                    all_results.append(r)
        except Exception:
            continue
    # Resolve Sogou JS redirect URLs and filter bad results
    bad_domains = [
        "qidian.com",          # 起点
        "book.qq.com",         # QQ阅读
        "novel.qq.com",        # QQ阅读
        "chuangshi.qq.com",    # 创世/QQ阅读
        "bookresource.qq.com", # QQ阅读资源
    ]
    chapter_patterns = ["/chapter/", "/read/", "/ch", "/Chap", "/Html/"]
    filtered = []
    for r in all_results:
        if "sogou.com/link" in r["url"]:
            real = _resolve_sogou_redirect(r["url"])
            if real:
                r["url"] = real
        # Skip bot-protected sites
        if any(d in r["url"] for d in bad_domains):
            continue
        # Skip individual chapter pages (not catalogs)
        if any(p in r["url"] for p in chapter_patterns):
            continue
        # Skip ad/sponsored results with obviously bad titles
        if re.match(r"^(作者|类型|正版)", r["title"]):
            continue
        # Transform QQ reader URLs to catalog pages
        r["url"] = _normalize_catalog_url(r["url"])
        filtered.append(r)
    all_results = filtered
    # Clean up titles: strip leading/trailing URLs and domains
    for r in all_results:
        t = r["title"]
        # "domain.comhttps://..." → "https://..."
        if "http" in t:
            m = re.match(r"^(?:[\w.-]+)?(https?://.+)", t)
            if m:
                t = m.group(1)
        # Pure URL or bare domain as title → try to extract from snippet
        if t.startswith("http") or re.match(r"^[\w.-]+\.[a-z]{2,}$", t):
            snippet = r.get("snippet", "")
            # Try to pull a real title from the snippet
            m = re.search(r"《(.+?)》", snippet)
            if m:
                t = m.group(1)
            else:
                # Strip leading date/time patterns
                t = re.sub(r"^[\d]{4}年[\d]{1,2}月[\d]{1,2}日?\s*[·.•]\s*", "", snippet)
                t = re.sub(r"^[\d]+\s*(天|小时|分钟|月|年|秒)[之]?[前后]?\s*[·.•]\s*", "", t)
                t = t[:60] or snippet[:60]
        r["title"] = t

    # Sort: results whose title contains the query first
    def rank(r):
        t = r["title"].lower()
        if t == q_lower:
            return 0
        if q_lower in t:
            return 1
        return 2
    all_results.sort(key=rank)
    return all_results[:20]


@app.route("/search")
def search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"results": []})

    try:
        results = search_direct(q)
        if results:
            return jsonify({"results": results[:15]})
    except Exception as e:
        return jsonify({"results": [], "error": str(e)})

    return jsonify({"results": [], "error": "未找到结果，请尝试其他关键词"})


# ============ Browse (Hot novels from 883zw) ============

@app.route("/browse")
def browse():
    """Return popular novels from 883zw homepage."""
    try:
        resp = requests.get("https://www.883zw.com", headers=HEADERS, timeout=10)
        html = resp.content.decode("utf-8", errors="replace")
        soup = BeautifulSoup(html, "html.parser")
        novels = []
        seen = set()
        for a in soup.select("a[href]"):
            href = (a.get("href") or "").strip()
            text = a.get_text(strip=True)
            if not href or not text or "/book/" not in href:
                continue
            if len(text) < 2 or len(text) > 40:
                continue
            full_url = urljoin("https://www.883zw.com", href)
            if full_url in seen:
                continue
            seen.add(full_url)
            novels.append({"title": text, "url": full_url})
        return jsonify({"results": novels[:100]})
    except Exception as e:
        return jsonify({"results": [], "error": str(e)})


# ============ Chapter catalog ============

CHAPTER_RX = re.compile(
    r"第[0-9零一二三四五六七八九十百千]+[章节回卷]|"
    r"Chapter\s*\d+|"
    r"^\d+[、\.\s]",
    re.IGNORECASE,
)

# Chinese numeral to integer mapping
_CN_NUM = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
           "十": 10, "百": 100, "千": 1000}


def _parse_chapter_num(text):
    """Extract chapter number from title. Returns (number, text) or (None, text)."""
    # Arabic numeral: "第353章" → 353
    m = re.search(r"第\s*(\d+)\s*[章节回卷]", text)
    if m:
        return int(m.group(1)), text
    # Chinese numeral: "第一千零一章" → 1001
    m = re.search(r"第\s*([零一二三四五六七八九十百千万]+)\s*[章节回卷]", text)
    if m:
        s = m.group(1)
        total = 0
        section = 0
        for ch in s:
            if ch == "万":
                total += (section or 1) * 10000
                section = 0
            elif ch == "千":
                total += (section or 1) * 1000
                section = 0
            elif ch == "百":
                total += (section or 1) * 100
                section = 0
            elif ch == "十":
                total += (section or 1) * 10
                section = 0
            else:
                section = _CN_NUM.get(ch, 0)
        total += section
        return total, text
    # "Chapter 5" or "Ch. 5"
    m = re.search(r"Chapter\s*(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), text
    # Plain number: "5、标题" or "5. 标题"
    m = re.match(r"(\d+)\s*[、\.\s]", text)
    if m:
        return int(m.group(1)), text
    return None, text


def extract_chapters(html, base_url):
    """Parse a novel index page and extract chapter links."""
    soup = BeautifulSoup(html, "html.parser")

    # Remove nav/footer noise
    for tag in soup.select("script, style, nav, footer, .footer, .header, .nav, .sidebar, .topbar, .copy, .hot"):
        tag.decompose()

    chapters = []
    seen_urls = set()
    seen_nums = set()
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        text = (a.get_text(strip=True) or "")
        if not href or not text or href.startswith("javascript:") or href == "#":
            continue
        if len(text) > 80 or len(text) < 2:
            continue
        full_url = urljoin(base_url, href).split("?")[0].split("#")[0]
        if full_url in seen_urls:
            continue
        if not CHAPTER_RX.search(text):
            continue
        num, _ = _parse_chapter_num(text)
        if num is not None and num in seen_nums:
            continue
        seen_urls.add(full_url)
        if num is not None:
            seen_nums.add(num)
        chapters.append({"title": text, "url": full_url, "_num": num})

    # Sort by chapter number ascending (non-numbered items like 番外 go last)
    chapters.sort(key=lambda c: (c["_num"] is None, c["_num"] or 0))
    for c in chapters:
        del c["_num"]
    return chapters[:2000]


def _fetch_url(url):
    """Fetch a URL with fallback strategies (SSL, HTTP fallback)."""
    for hdrs in [HEADERS, DESKTOP_HEADERS]:
        for attempt in [
            lambda u: requests.get(u, headers=hdrs, timeout=15),
            lambda u: requests.get(u, headers=hdrs, timeout=15, verify=False),
            lambda u: requests.get(u.replace("https://", "http://"), headers=hdrs, timeout=15),
        ]:
            try:
                resp = attempt(url)
                if resp.status_code == 200:
                    resp.encoding = resp.apparent_encoding or "utf-8"
                    return resp
            except Exception:
                continue
    return None


@app.route("/catalog")
def catalog():
    url = request.args.get("url", "").strip()
    if not url:
        return jsonify({"error": "缺少 url 参数"}), 400

    # Resolve Sogou redirect if present
    if "sogou.com/link" in url:
        real = _resolve_sogou_redirect(url)
        if real:
            url = real

    # Transform known URL patterns to catalog pages
    url = _normalize_catalog_url(url)

    resp = _fetch_url(url)
    if resp is None:
        return jsonify({"error": "无法访问该网址"}), 400

    # Bot detection
    if resp.status_code in (202, 403, 429) or len(resp.text) < 500:
        return jsonify({"error": "该网站有反爬保护，请尝试其他搜索结果"}), 400

    chapters = extract_chapters(resp.text, url)

    # If no chapters found, try to find catalog link on this page
    if not chapters:
        alt_url = _find_catalog_link(resp.text, url)
        if alt_url:
            resp2 = _fetch_url(alt_url)
            if resp2 is not None:
                chapters = extract_chapters(resp2.text, alt_url)
                if chapters:
                    url = alt_url

    # Extract novel title
    soup = BeautifulSoup(resp.text, "html.parser")
    title_tag = soup.select_one("title")
    novel_title = title_tag.get_text(strip=True) if title_tag else ""
    novel_title = re.sub(r"[-_|—–].*$", "", novel_title).strip()

    return jsonify({
        "title": novel_title or "未知书名",
        "url": url,
        "chapters": chapters,
    })


# ============ Download full novel ============

import time as _time

@app.route("/download")
def download():
    """Stream all chapters as a downloadable text file with SSE progress."""
    url = request.args.get("url", "").strip()
    if not url:
        return jsonify({"error": "缺少 url 参数"}), 400

    if "sogou.com/link" in url:
        real = _resolve_sogou_redirect(url)
        if real:
            url = real
    url = _normalize_catalog_url(url)

    resp = _fetch_url(url)
    if resp is None:
        return jsonify({"error": "无法访问该网址"}), 400

    chapters = extract_chapters(resp.text, url)
    if not chapters:
        alt_url = _find_catalog_link(resp.text, url)
        if alt_url:
            resp2 = _fetch_url(alt_url)
            if resp2 is not None:
                chapters = extract_chapters(resp2.text, alt_url)

    if not chapters:
        return jsonify({"error": "未找到章节目录"}), 400

    soup = BeautifulSoup(resp.text, "html.parser")
    title_tag = soup.select_one("title")
    novel_title = title_tag.get_text(strip=True) if title_tag else ""
    novel_title = re.sub(r"[-_|—–].*$", "", novel_title).strip()

    def generate():
        all_text = []
        total = len(chapters)
        for i, ch in enumerate(chapters):
            try:
                ch_resp = _fetch_url(ch["url"])
                if ch_resp is None:
                    text = f"\n\n=== {ch['title']} ===\n[无法获取]\n"
                else:
                    extracted = trafilatura.extract(ch_resp.text, output_format="txt")
                    if extracted:
                        text = f"\n\n{ch['title']}\n\n{extracted.strip()}"
                    else:
                        text = f"\n\n{ch['title']}\n\n[未能提取正文]"
                all_text.append(text)
            except Exception:
                all_text.append(f"\n\n{ch['title']}\n\n[获取失败]")

            # Send SSE progress every 5 chapters or last chapter
            if (i + 1) % 5 == 0 or i == total - 1:
                yield f"data: {json.dumps({'progress': i + 1, 'total': total, 'title': ch['title']})}\n\n"
            _time.sleep(0.15)  # avoid rate limiting

        full = f"{novel_title}\n{'=' * 40}\n" + "".join(all_text)
        yield f"data: {json.dumps({'done': True, 'title': novel_title, 'text': full})}\n\n"

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


# ============ Bookshelf ============

import threading

_bookshelf_lock = threading.Lock()
_bookshelf_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bookshelf.json")


def _load_bookshelf():
    try:
        with open(_bookshelf_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save_bookshelf(data):
    with open(_bookshelf_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


@app.route("/bookshelf", methods=["GET"])
def bookshelf_list():
    with _bookshelf_lock:
        return jsonify(_load_bookshelf())


@app.route("/bookshelf", methods=["POST"])
def bookshelf_save():
    """Save/update a book entry. Body: {title, bookUrl, catalogUrl, chapterTitle, chapterUrl}"""
    entry = request.get_json()
    if not entry or not entry.get("bookUrl"):
        return jsonify({"error": "缺少 bookUrl"}), 400
    with _bookshelf_lock:
        shelf = _load_bookshelf()
        # Update existing or append new
        for b in shelf:
            if b.get("bookUrl") == entry["bookUrl"]:
                b.update(entry)
                _save_bookshelf(shelf)
                return jsonify({"ok": True, "updated": True})
        shelf.append(entry)
        _save_bookshelf(shelf)
    return jsonify({"ok": True, "updated": False})


@app.route("/bookshelf", methods=["DELETE"])
def bookshelf_delete():
    url = request.args.get("url", "").strip()
    if not url:
        return jsonify({"error": "缺少 url 参数"}), 400
    with _bookshelf_lock:
        shelf = _load_bookshelf()
        shelf = [b for b in shelf if b.get("bookUrl") != url and b.get("catalogUrl") != url]
        _save_bookshelf(shelf)
    return jsonify({"ok": True})


if __name__ == "__main__":
    import os as _os
    port = int(_os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
