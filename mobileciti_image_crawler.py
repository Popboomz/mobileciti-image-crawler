#!/usr/bin/env python3
"""Mobileciti 产品图片爬取脚本。

功能：
1) 支持直接传入一个或多个产品链接抓取图片
2) 支持从本地 CSV 按关键词匹配商品链接
3) 支持按品牌/型号在站内搜索结果中自动翻页收集商品链接
4) 支持从分类页或搜索结果页自动翻页批量抓取
5) 支持基于 manifest.csv 的断点续爬
6) 自动提取产品页 JSON-LD + HTML 中的原图链接并下载到本地

示例：
  python3 mobileciti_image_crawler.py --url https://www.mobileciti.com.au/apple-iphone-17-pro-max-512gb-deep-blue
  python3 mobileciti_image_crawler.py --brand Apple --model "iPhone 17 Pro Max" --max-pages 3 --out mobileciti_i17
  python3 mobileciti_image_crawler.py --query "Samsung Galaxy S26" --max-pages 5 --out samsung_s26
  python3 mobileciti_image_crawler.py --listing-url https://www.mobileciti.com.au/mobile-phones/samsung-phones --max-pages 2
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT_DIR = Path(__file__).resolve().parent
BASE = "https://www.mobileciti.com.au"
IMG_HOST_PATH = "/media/catalog/product/"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
ACCESSORY_TERMS = (
    "case",
    "cover",
    "screen protector",
    "protector",
    "glass",
    "charger",
    "cable",
    "adapter",
    "magsafe",
    "mount",
    "holder",
    "wallet",
    "strap",
    "band",
    "dock",
    "stand",
    "stylus",
    "earbuds",
    "earphones",
    "headphones",
    "speaker",
    "power bank",
    "watch",
    "tablet",
    "keyboard",
    "mouse",
    "sim card",
)
BRAND_LISTING_URLS = {
    "apple": f"{BASE}/mobile-phones/apple-iphone",
    "samsung": f"{BASE}/mobile-phones/samsung-phones",
    "motorola": f"{BASE}/mobile-phones/motorola-phones",
    "oppo": f"{BASE}/mobile-phones/oppo-phones",
    "tcl": f"{BASE}/mobile-phones/tcl-phones",
    "xiaomi": f"{BASE}/mobile-phones/xiaomi-phones",
    "opel": f"{BASE}/mobile-phones/opel-phones",
    "aspera": f"{BASE}/mobile-phones/aspera-phones",
    "hmd": f"{BASE}/mobile-phones/hmd-phones",
    "google": f"{BASE}/mobile-phones/google-pixel-phones",
    "google pixel": f"{BASE}/mobile-phones/google-pixel-phones",
    "huawei": f"{BASE}/mobile-phones/huawei-phones",
    "nokia": f"{BASE}/mobile-phones/nokia-phones",
    "alcatel": f"{BASE}/mobile-phones/alcatel-phones",
    "zte": f"{BASE}/mobile-phones/zte-phones",
}


@dataclass
class DownloadRecord:
    product_url: str
    image_url: str
    local_file: str
    status: str
    size: int


@dataclass
class ProductCandidate:
    title: str
    url: str


def configure_stdio() -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if not stream or not hasattr(stream, "reconfigure"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def make_session(timeout: int = 20, retries: int = 2, user_agent: str = UA) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=0.5,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({"User-Agent": user_agent})
    session.timeout = timeout
    return session


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_url(u: str) -> str:
    if not u:
        return ""
    u = u.strip()
    if u.startswith("//"):
        u = "https:" + u
    return u


def absolute_url(candidate: str, base: str) -> str:
    if not candidate:
        return ""
    c = normalize_url(candidate)
    if c.startswith("http://") or c.startswith("https://"):
        return c
    return urljoin(base, c)


def normalize_match_text(text: str) -> str:
    text = unescape(text or "")
    text = text.replace("+", " plus ")
    text = text.replace("&", " and ")
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return normalize_space(text)


def tokenize_terms(text: str) -> List[str]:
    return [token for token in normalize_match_text(text).split() if token]


def update_query_params(url: str, **params: Optional[object]) -> str:
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in params.items():
        if value in (None, ""):
            query.pop(key, None)
        else:
            query[key] = str(value)
    return urlunparse((parts.scheme, parts.netloc, parts.path, parts.params, urlencode(query, doseq=True), ""))


def build_search_url(query: str, page: int = 1) -> str:
    return update_query_params(f"{BASE}/catalogsearch/result/index/", q=query, p=page if page > 1 else None)


def is_mobileciti_media(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in {"http", "https"} and IMG_HOST_PATH in p.path


def has_image_ext(url: str) -> bool:
    return any(url.lower().split("?")[0].endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"))


def is_bad_img(url: str) -> bool:
    low = url.lower()
    if "loader" in low or "logo" in low or "icon" in low:
        return True
    return not has_image_ext(url)


def fetch_html(session: requests.Session, url: str) -> Optional[str]:
    try:
        r = session.get(url, timeout=getattr(session, "timeout", 20))
        if r.status_code >= 400:
            return None
        r.encoding = r.encoding or "utf-8"
        return r.text
    except Exception:
        return None


def parse_json_candidates(html: str) -> List[str]:
    candidates: List[str] = []
    script_blocks = re.findall(
        r"<script[^>]*type=\"application/ld\\+json\"[^>]*>(.*?)</script>",
        html,
        flags=re.I | re.S,
    )
    for block in script_blocks:
        block = block.strip()
        if not block:
            continue
        block = block.replace("&quot;", '"').replace("&apos;", "'")
        block = block.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        try:
            import json

            obj = json.loads(block)
        except Exception:
            continue

        stack = [obj]
        while stack:
            current = stack.pop()
            if isinstance(current, dict):
                for key, value in current.items():
                    if key == "image":
                        if isinstance(value, str):
                            candidates.append(value)
                        elif isinstance(value, list):
                            candidates.extend([item for item in value if isinstance(item, str)])
                    if isinstance(value, (dict, list)):
                        stack.append(value)
            elif isinstance(current, list):
                stack.extend(current)
    return candidates


def parse_script_url_candidates(html: str) -> List[str]:
    candidates: List[str] = []
    normalized = html.replace("\\/", "/").replace("\\\\/", "/")
    for text in (html, normalized):
        candidates.extend(
            re.findall(
                r"https?://[^\"'\s>]+/media/catalog/product/[^\"'\s>]+",
                text,
                flags=re.I,
            )
        )
        candidates.extend(
            re.findall(
                r"/media/catalog/product/[^\"'\s>]+",
                text,
                flags=re.I,
            )
        )
    return candidates


def parse_html_attr_candidates(html: str, page_url: str) -> List[str]:
    attrs: List[str] = []
    attr_re = re.compile(
        r"(?:srcset|src|data-src|data-full|data-original|data-srcset|href)\s*=\s*(?:\"([^\"]+)\"|'([^']+)')",
        flags=re.I,
    )
    for match in attr_re.finditer(html):
        raw = match.group(1) or match.group(2)
        if not raw:
            continue
        if "," in raw and any(ch.isdigit() for ch in raw):
            for item in raw.split(","):
                part = item.strip().split()[0]
                attrs.append(absolute_url(part, page_url))
            continue
        attrs.append(absolute_url(raw.strip(), page_url))
    return attrs


def parse_url_candidates(html: str, page_url: str) -> List[str]:
    urls: List[str] = []
    urls.extend(parse_json_candidates(html))
    urls.extend(parse_script_url_candidates(html))
    urls.extend(parse_html_attr_candidates(html, page_url))
    return urls


def parse_image_size_score(url: str) -> int:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    width = int(query.get("width", ["0"])[0]) if query.get("width") else 0
    height = int(query.get("height", ["0"])[0]) if query.get("height") else 0
    area = width * height

    img_type = (query.get("image-type") or [""])[0].lower()
    type_score = {
        "full": 50000,
        "image": 40000,
        "small_image": 15000,
        "thumbnail": 100,
    }.get(img_type, 1000)

    return area * 10 + type_score


def dedupe_images(urls: Iterable[str], base: str) -> List[str]:
    normalized: Dict[str, str] = {}
    by_base: Dict[str, List[str]] = defaultdict(list)

    for url in urls:
        url = normalize_url(url)
        url = absolute_url(url, base)
        if not is_mobileciti_media(url) or is_bad_img(url):
            continue
        if url.lower().startswith("javascript:"):
            continue

        key = url.split("?")[0].lower()
        by_base[key].append(url)

    for key, group in by_base.items():
        best = max(group, key=parse_image_size_score)
        normalized[key] = best

    return [normalized[key] for key in sorted(normalized.keys())]


def safe_slug_from_url(url: str, limit: int = 120) -> str:
    parsed = urlparse(url)
    slug = parsed.path.strip("/").split("/")[-1] or "product"
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", slug)
    return slug[:limit]


def clear_product_files(model_dir: Path, product_slug: str) -> None:
    if not model_dir.exists():
        return
    prefix = f"{product_slug}_"
    for child in model_dir.iterdir():
        if child.is_file() and child.name.startswith(prefix):
            child.unlink()


def download_image(session: requests.Session, img_url: str, out_file: Path) -> int:
    r = session.get(img_url, stream=True, timeout=getattr(session, "timeout", 20))
    if r.status_code >= 400:
        raise RuntimeError(f"http {r.status_code}")

    total = 0
    with out_file.open("wb") as f:
        for chunk in r.iter_content(chunk_size=8192):
            if not chunk:
                continue
            f.write(chunk)
            total += len(chunk)
    return total


def extract_product_images(session: requests.Session, product_url: str) -> List[str]:
    html = fetch_html(session, product_url)
    if not html:
        return []

    urls = parse_url_candidates(html, product_url)
    urls = dedupe_images(urls, product_url)
    urls.sort()
    return urls


def strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "")


def extract_title_from_html(html: str) -> str:
    patterns = (
        r"<meta[^>]+property=\"og:title\"[^>]+content=\"([^\"]+)\"",
        r"<meta[^>]+name=\"title\"[^>]+content=\"([^\"]+)\"",
        r"<title>(.*?)</title>",
    )
    for pattern in patterns:
        match = re.search(pattern, html, flags=re.I | re.S)
        if not match:
            continue
        title = normalize_space(unescape(strip_tags(match.group(1))))
        title = re.sub(r"\s*\|\s*Mobileciti.*$", "", title, flags=re.I)
        if title:
            return title
    return ""


def resolve_product_title(session: requests.Session, product_url: str, known_title: str = "") -> str:
    title = normalize_space(known_title)
    if title:
        return title
    html = fetch_html(session, product_url)
    if not html:
        return ""
    return extract_title_from_html(html)


def extract_product_candidates(html: str, page_url: str) -> List[ProductCandidate]:
    candidates: List[ProductCandidate] = []
    seen: Set[str] = set()
    pattern = re.compile(
        r"<a[^>]*class=\"product-item-link\"[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>",
        flags=re.I | re.S,
    )
    for href, title_html in pattern.findall(html):
        url = absolute_url(unescape(href), page_url).split("#")[0]
        title = normalize_space(unescape(strip_tags(title_html)))
        if not title or not url:
            continue
        if "mobileciti" not in urlparse(url).netloc:
            continue
        if url in seen:
            continue
        seen.add(url)
        candidates.append(ProductCandidate(title=title, url=url))
    return candidates


def extract_next_page_url(html: str, page_url: str) -> Optional[str]:
    match = re.search(
        r"<li[^>]*pages-item-next[^>]*>.*?<a[^>]*href=\"([^\"]+)\"",
        html,
        flags=re.I | re.S,
    )
    if not match:
        return None
    return absolute_url(unescape(match.group(1)), page_url)


def is_accessory_title(title: str) -> bool:
    title_norm = normalize_match_text(title)
    return any(term in title_norm for term in ACCESSORY_TERMS)


def title_matches_terms(title: str, required_terms: Iterable[str], exclude_accessories: bool = True) -> bool:
    title_norm = normalize_match_text(title)
    title_tokens = set(title_norm.split())
    needed = [term for term in required_terms if term]
    if needed and any(term not in title_tokens for term in needed):
        return False
    if exclude_accessories and is_accessory_title(title):
        return False
    return True


def clean_title_for_model(title: str) -> str:
    text = normalize_space(unescape(title))
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\b(open box|as new|white box|renewed|refurbished|excellent condition|good condition|good)\b", " ", text, flags=re.I)
    text = re.sub(r"\b\d+(?:tb|gb)\b", " ", text, flags=re.I)
    text = re.sub(r"\b\d+gb/\d+gb\b", " ", text, flags=re.I)
    text = re.sub(r"\b\d+/\d+gb\b", " ", text, flags=re.I)
    text = re.sub(r"\b\d+gb ram\b", " ", text, flags=re.I)
    text = re.sub(r"\bdual sim\b", " ", text, flags=re.I)
    text = re.sub(r"\bsm-[a-z0-9-]+\b", " ", text, flags=re.I)
    text = re.sub(r"\s+-\s+.*$", " ", text)
    return normalize_space(text)


def model_slug_from_title(title: str, fallback_url: str) -> str:
    cleaned = clean_title_for_model(title)
    if not cleaned:
        return safe_slug_from_url(fallback_url)

    color_words = {
        "black",
        "white",
        "blue",
        "red",
        "green",
        "pink",
        "gold",
        "silver",
        "grey",
        "gray",
        "purple",
        "violet",
        "titanium",
        "coral",
        "midnight",
        "starlight",
        "graphite",
        "lavender",
        "cream",
        "navy",
        "cobalt",
        "burgundy",
        "yellow",
        "orange",
        "space",
        "sky",
        "phantom",
    }
    parts = cleaned.split()
    while parts and parts[-1].lower() in color_words:
        parts.pop()
    cleaned = " ".join(parts) or cleaned

    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", cleaned).strip("._-").lower()
    return slug[:120] or safe_slug_from_url(fallback_url)


def search_candidates_from_listing_pages(
    session: requests.Session,
    start_url: str,
    max_pages: int,
    max_items: Optional[int],
    pause: float,
    required_terms: Iterable[str],
    exclude_accessories: bool,
) -> List[ProductCandidate]:
    page_url = absolute_url(start_url, BASE)
    results: List[ProductCandidate] = []
    seen: Set[str] = set()
    page_no = 1
    page_limit = max_pages if max_pages > 0 else None

    while page_url:
        html = fetch_html(session, page_url)
        if not html:
            print(f"[搜索页 {page_no}] 获取失败: {page_url}")
            break

        candidates = extract_product_candidates(html, page_url)
        kept = 0
        for candidate in candidates:
            if not title_matches_terms(candidate.title, required_terms, exclude_accessories=exclude_accessories):
                continue
            if candidate.url in seen:
                continue
            seen.add(candidate.url)
            results.append(candidate)
            kept += 1
            if max_items and len(results) >= max_items:
                break

        print(f"[搜索页 {page_no}] 候选={len(candidates)}, 命中={kept}, 累计={len(results)}")

        if max_items and len(results) >= max_items:
            break
        if page_limit and page_no >= page_limit:
            break

        next_url = extract_next_page_url(html, page_url)
        if not next_url or next_url == page_url:
            break

        page_url = next_url
        page_no += 1
        time.sleep(pause)

    return results


def search_candidates_from_query(
    session: requests.Session,
    query: str,
    max_pages: int,
    max_items: Optional[int],
    pause: float,
    required_terms: Iterable[str],
) -> List[ProductCandidate]:
    return search_candidates_from_listing_pages(
        session=session,
        start_url=build_search_url(query=query, page=1),
        max_pages=max_pages,
        max_items=max_items,
        pause=pause,
        required_terms=required_terms,
        exclude_accessories=True,
    )


def search_urls_from_csv(csv_path: Path, keyword: str, max_items: Optional[int]) -> List[str]:
    if not csv_path.exists():
        return []

    kw = keyword.strip().lower()
    if not kw:
        return []

    limit = 20 if max_items is None else max_items
    out: List[str] = []

    try:
        with csv_path.open("r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
    except Exception:
        return []

    for row in rows[1:]:
        if not row:
            continue
        text = " ".join(row).lower()
        if kw in text:
            for cell in row:
                if cell.lower().startswith("https://") and "mobileciti" in cell.lower():
                    out.append(cell.strip())
                    break

    seen: Set[str] = set()
    uniq: List[str] = []
    for url in out:
        if url in seen:
            continue
        seen.add(url)
        uniq.append(url)
        if limit and len(uniq) >= limit:
            break
    return uniq


def load_manifest(manifest_path: Path) -> List[DownloadRecord]:
    if not manifest_path.exists():
        return []

    records: List[DownloadRecord] = []
    try:
        with manifest_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                records.append(
                    DownloadRecord(
                        product_url=(row.get("product_url") or "").strip(),
                        image_url=(row.get("image_url") or "").strip(),
                        local_file=(row.get("local_file") or "").strip(),
                        status=(row.get("status") or "").strip(),
                        size=int((row.get("size_bytes") or "0").strip() or 0),
                    )
                )
    except Exception:
        return []
    return records


def group_records_by_product(records: Iterable[DownloadRecord]) -> Dict[str, List[DownloadRecord]]:
    grouped: Dict[str, List[DownloadRecord]] = {}
    for record in records:
        grouped.setdefault(record.product_url, []).append(record)
    return grouped


def flatten_records(records_by_product: Dict[str, List[DownloadRecord]]) -> List[DownloadRecord]:
    rows: List[DownloadRecord] = []
    for records in records_by_product.values():
        rows.extend(records)
    return rows


def write_manifest(manifest_path: Path, records: Iterable[DownloadRecord]) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["product_url", "image_url", "local_file", "status", "size_bytes"])
        for record in records:
            writer.writerow([record.product_url, record.image_url, record.local_file, record.status, record.size])


def is_product_complete(records: List[DownloadRecord]) -> bool:
    if not records:
        return False
    statuses = [record.status for record in records]
    if any(status == "no_images" for status in statuses):
        return True
    return all(status == "ok" for status in statuses)


def resolve_direct_query(args: argparse.Namespace) -> str:
    explicit_sources = bool(args.url or args.urls_file or args.keyword or args.query or args.brand or args.model or args.listing_url)
    if args.query:
        return args.query.strip()
    if args.terms and not explicit_sources:
        return " ".join(args.terms).strip()
    if explicit_sources:
        return ""

    try:
        return input("请输入品牌或型号: ").strip()
    except EOFError:
        return ""


def build_brand_listing_url(brand_text: str) -> Optional[str]:
    brand_key = normalize_space(normalize_match_text(brand_text))
    return BRAND_LISTING_URLS.get(brand_key)


def resolve_brand_listing_source(args: argparse.Namespace) -> Optional[str]:
    if args.listing_url or args.model:
        return None
    if args.brand:
        return build_brand_listing_url(args.brand)
    if args.query:
        return build_brand_listing_url(args.query)
    return None


def build_required_terms(args: argparse.Namespace) -> List[str]:
    if args.brand or args.model:
        return tokenize_terms(" ".join(part for part in [args.brand, args.model] if part))
    if args.query:
        return tokenize_terms(args.query)
    return []


def merge_candidates(candidates: Iterable[ProductCandidate]) -> List[ProductCandidate]:
    merged: Dict[str, ProductCandidate] = {}
    for candidate in candidates:
        url = absolute_url(candidate.url.strip(), BASE)
        if not url:
            continue
        try:
            netloc = urlparse(url).netloc
        except Exception:
            netloc = ""
        if "mobileciti" not in netloc or not url.startswith("http"):
            continue
        url = url.split("#")[0]
        existing = merged.get(url)
        title = normalize_space(candidate.title)
        if existing is None:
            merged[url] = ProductCandidate(title=title, url=url)
            continue
        if title and not existing.title:
            merged[url] = ProductCandidate(title=title, url=url)
    return list(merged.values())


def has_task_input(args: argparse.Namespace) -> bool:
    return bool(args.url or args.urls_file or args.keyword or args.query or args.brand or args.model or args.listing_url or args.terms)


def collect_product_candidates(args: argparse.Namespace, session: requests.Session) -> List[ProductCandidate]:
    candidates: List[ProductCandidate] = []

    if args.url:
        candidates.extend(ProductCandidate(title="", url=url) for url in args.url)

    if args.urls_file:
        path = Path(args.urls_file)
        if path.exists():
            candidates.extend(
                ProductCandidate(title="", url=line.strip())
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )

    if args.keyword:
        candidates.extend(
            ProductCandidate(title="", url=url)
            for url in search_urls_from_csv(Path(args.from_csv), args.keyword, args.max_products)
        )

    required_terms = build_required_terms(args)
    brand_listing_url = resolve_brand_listing_source(args)
    if brand_listing_url:
        candidates.extend(
            search_candidates_from_listing_pages(
                session=session,
                start_url=brand_listing_url,
                max_pages=args.max_pages,
                max_items=args.max_products,
                pause=args.pause,
                required_terms=[],
                exclude_accessories=False,
            )
        )

    query = args.query or " ".join(part for part in [args.brand, args.model] if part).strip()
    if query and not brand_listing_url:
        candidates.extend(
            search_candidates_from_query(
                session=session,
                query=query,
                max_pages=args.max_pages,
                max_items=args.max_products,
                pause=args.pause,
                required_terms=required_terms or tokenize_terms(query),
            )
        )

    if args.listing_url:
        candidates.extend(
            search_candidates_from_listing_pages(
                session=session,
                start_url=args.listing_url,
                max_pages=args.max_pages,
                max_items=args.max_products,
                pause=args.pause,
                required_terms=required_terms,
                exclude_accessories=bool(required_terms),
            )
        )

    return merge_candidates(candidates)


def crawl_product(session: requests.Session, product_url: str, model_dir: Path, pause: float) -> List[DownloadRecord]:
    records: List[DownloadRecord] = []
    imgs = extract_product_images(session, product_url)

    if not imgs:
        return [DownloadRecord(product_url=product_url, image_url="", local_file="", status="no_images", size=0)]

    model_dir.mkdir(parents=True, exist_ok=True)
    product_slug = safe_slug_from_url(product_url)
    clear_product_files(model_dir, product_slug)

    for index, img_url in enumerate(imgs, start=1):
        ext = Path(urlparse(img_url).path).suffix.lower() or ".jpg"
        out_file = model_dir / f"{product_slug}_{index:02d}{ext}"

        try:
            size = download_image(session, img_url, out_file)
            status = "ok"
        except Exception as e:
            size = 0
            status = f"fail: {e}"

        records.append(
            DownloadRecord(
                product_url=product_url,
                image_url=img_url,
                local_file=str(out_file.relative_to(model_dir.parents[1])),
                status=status,
                size=size,
            )
        )
        time.sleep(pause)

    return records


def run_task(args: argparse.Namespace, session: requests.Session) -> int:
    product_candidates = collect_product_candidates(args, session)
    product_urls = [candidate.url for candidate in product_candidates]
    if not product_candidates:
        print("未找到可处理的产品链接。请换个品牌或型号再试。")
        return 1

    out_dir = Path(args.out)
    images_root = out_dir / "image"
    images_root.mkdir(parents=True, exist_ok=True)
    manifest = out_dir / "manifest.csv"

    existing_records = [] if args.fresh else load_manifest(manifest)
    records_by_product = group_records_by_product(existing_records)
    skipped = 0

    for index, candidate in enumerate(product_candidates, start=1):
        product_url = candidate.url
        existing = records_by_product.get(product_url, [])
        if not args.fresh and is_product_complete(existing):
            skipped += 1
            print(f"[{index}/{len(product_urls)}] 跳过(已完成): {product_url}")
            continue

        title = resolve_product_title(session, product_url, candidate.title)
        model_folder = model_slug_from_title(title, fallback_url=product_url)
        model_dir = images_root / model_folder

        print(f"[{index}/{len(product_urls)}] 抓取中: {product_url}")
        records_by_product[product_url] = crawl_product(session, product_url, model_dir, args.pause)
        write_manifest(manifest, flatten_records(records_by_product))

    all_records = flatten_records(records_by_product)
    write_manifest(manifest, all_records)

    selected_urls = set(product_urls)
    selected_records = [record for record in all_records if record.product_url in selected_urls]
    ok = sum(1 for record in selected_records if record.status == "ok")
    fail = sum(1 for record in selected_records if record.status != "ok" and record.status != "no_images")
    empty = sum(1 for record in selected_records if record.status == "no_images")

    print(f"完成。成功={ok}, 失败={fail}, 无图={empty}, 跳过={skipped}, 清单={manifest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mobileciti 产品图片抓取工具")
    parser.add_argument("terms", nargs="*", help="直接输入品牌或型号，不用加 --query")
    parser.add_argument("--url", action="append", help="直接传入产品页 URL，可以重复")
    parser.add_argument("--urls-file", help="每行一个 URL 的文件")
    parser.add_argument("--keyword", help="按关键字从 CSV 中匹配商品（例如 'iPhone 17 Pro Max'）")
    parser.add_argument("--from-csv", default="mobileciti-phones.csv", help="关键词匹配的 CSV 文件路径")
    parser.add_argument("--query", help="站内搜索关键字，会自动翻页收集商品链接")
    parser.add_argument("--brand", help="品牌，例如 Apple / Samsung")
    parser.add_argument("--model", help="型号，例如 'iPhone 17 Pro Max'")
    parser.add_argument("--listing-url", help="分类页或搜索结果页 URL，会自动翻页")
    parser.add_argument("--max-pages", type=int, default=0, help="自动翻页最大页数，0 表示直到最后一页")
    parser.add_argument("--max-products", type=int, help="最多抓取的商品数；CSV 关键字模式默认 20，翻页模式默认不限")
    parser.add_argument("--out", default=str(ROOT_DIR), help="根目录；默认就是当前脚本所在目录")
    parser.add_argument("--pause", type=float, default=0.6, help="请求间隔秒")
    parser.add_argument("--retries", type=int, default=2, help="HTTP 重试次数")
    parser.add_argument("--timeout", type=int, default=20, help="HTTP 超时（秒）")
    parser.add_argument("--ua", default=UA, help="User-Agent")
    parser.add_argument("--fresh", action="store_true", help="忽略已有 manifest.csv，从头抓取")
    return parser


def build_task_args(base_args: argparse.Namespace, query: str = "") -> argparse.Namespace:
    task_args = argparse.Namespace(**vars(base_args))
    terms = list(getattr(task_args, "terms", []))
    task_args.terms = []
    if query:
        task_args.query = query.strip()
    elif terms and not (task_args.url or task_args.urls_file or task_args.keyword or task_args.query or task_args.brand or task_args.model or task_args.listing_url):
        task_args.query = " ".join(terms).strip()
    return task_args


def prompt_next_query() -> str:
    try:
        return input("请输入品牌或型号，直接回车退出: ").strip()
    except EOFError:
        return ""


def main() -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args()

    if not has_task_input(args):
        print(f"主程序: {Path(__file__).name}")
        print(f"图片目录: {Path(args.out).resolve() / 'image'}")
        print(f"清单文件: {Path(args.out).resolve() / 'manifest.csv'}")
        session = make_session(timeout=args.timeout, retries=args.retries, user_agent=args.ua)
        while True:
            query = prompt_next_query()
            if not query or query.lower() in {"q", "quit", "exit"}:
                print("已退出。")
                return 0

            task_args = build_task_args(args, query=query)
            run_task(task_args, session)
            print("可以继续输入下一个品牌或型号。")

    task_args = build_task_args(args)
    if not (task_args.url or task_args.urls_file or task_args.keyword or task_args.query or task_args.brand or task_args.model or task_args.listing_url):
        parser.error("至少需要输入品牌/型号，或使用 --url / --urls-file / --keyword / --query / --brand / --model / --listing-url")

    session = make_session(timeout=task_args.timeout, retries=task_args.retries, user_agent=task_args.ua)
    return run_task(task_args, session)


if __name__ == "__main__":
    sys.exit(main())
