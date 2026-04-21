#!/usr/bin/env python3
"""Mobileciti 产品图片爬取脚本

功能：
1) 支持直接传入一个或多个 product 链接抓取图片
2) 支持从本地 mobileciti CSV 文件按关键字匹配商品链接并抓取
3) 自动提取产品页中 JSON-LD + 图片资源中的原图链接（含不同分辨率）
4) 下载到本地并生成 manifest.csv

示例:
  python3 scrapers/mobileciti_image_crawler.py --url https://www.mobileciti.com.au/apple-iphone-17-pro-max-512gb-deep-blue
  python3 scrapers/mobileciti_image_crawler.py --keyword "iPhone 17 Pro Max" --from-csv mobileciti-phones.csv --out mobileciti-i17
  python3 scrapers/mobileciti_image_crawler.py --urls-file urls.txt --pause 0.8
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set
from urllib.parse import quote_plus, urljoin, urlparse, parse_qs, urlunparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


BASE = "https://www.mobileciti.com.au"
IMG_HOST_PATH = "/media/catalog/product/"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


@dataclass
class DownloadRecord:
    product_url: str
    image_url: str
    local_file: str
    status: str
    size: int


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
    session.request_kwargs = {"timeout": timeout}
    return session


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
        r = session.get(url, timeout=20)
        if r.status_code >= 400:
            return None
        r.encoding = r.encoding or "utf-8"
        return r.text
    except Exception:
        return None

def parse_json_candidates(html: str) -> List[str]:
    candidates: List[str] = []
    # 捕获 application/ld+json 中的 image 字段
    script_blocks = re.findall(
        r"<script[^>]*type=\"application/ld\\+json\"[^>]*>(.*?)</script>",
        html,
        flags=re.I | re.S,
    )
    for b in script_blocks:
        b = b.strip()
        if not b:
            continue
        # 处理实体或转义字符
        b = b.replace("&quot;", '"').replace("&apos;", "'")
        b = b.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        try:
            import json

            obj = json.loads(b)
        except Exception:
            continue

        stack = [obj]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                for k, v in cur.items():
                    if k == "image":
                        if isinstance(v, str):
                            candidates.append(v)
                        elif isinstance(v, list):
                            candidates.extend([x for x in v if isinstance(x, str)])
                    if isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(cur, list):
                stack.extend(cur)
    return candidates


def parse_script_url_candidates(html: str) -> List[str]:
    # 抓取 HTML 与转义后 HTML 中的媒体链接（去掉 \/ 和 \\/ 的转义）
    candidates: List[str] = []
    normalized = html.replace("\\/", "/").replace("\\\\/", "/")
    for txt in (html, normalized):
        candidates.extend(
            re.findall(
                r"https?://[^\"'\s>]+/media/catalog/product/[^\"'\s>]+",
                txt,
                flags=re.I,
            )
        )
        candidates.extend(
            re.findall(
                r"/media/catalog/product/[^\"'\s>]+",
                txt,
                flags=re.I,
            )
        )
    return candidates


def parse_html_attr_candidates(html: str, page_url: str) -> List[str]:
    # srcset/src 等字段里也可能藏着图片（包括 protocol-relative 的 //）
    attrs: List[str] = []
    attr_re = re.compile(
        r"(?:srcset|src|data-src|data-full|data-original|data-srcset|href)\s*=\s*(?:\"([^\"]+)\"|'([^']+)')",
        flags=re.I,
    )
    for m in attr_re.finditer(html):
        raw = m.group(1) or m.group(2)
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
    p = urlparse(url)
    q = parse_qs(p.query)
    width = int(q.get("width", ["0"])[0]) if q.get("width") else 0
    height = int(q.get("height", ["0"])[0]) if q.get("height") else 0
    area = width * height

    img_type = (q.get("image-type") or [""])[0].lower()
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

    for u in urls:
        u = normalize_url(u)
        u = absolute_url(u, base)
        if not is_mobileciti_media(u) or is_bad_img(u):
            continue
        if u.lower().startswith("javascript:"):
            continue

        key = u.split("?")[0].lower()
        by_base[key].append(u)

    for key, group in by_base.items():
        # 同一个文件名取分辨率最高的一张
        best = max(group, key=parse_image_size_score)
        normalized[key] = best

    # 稳定输出：先按文件名再按 query
    result = [normalized[k] for k in sorted(normalized.keys())]
    return result


def safe_slug_from_url(url: str, limit: int = 120) -> str:
    p = urlparse(url)
    slug = p.path.strip("/").split("/")[-1] or "product"
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", slug)
    return slug[:limit]


def download_image(session: requests.Session, img_url: str, out_file: Path) -> int:
    r = session.get(img_url, stream=True, timeout=20)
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

    # 去重 + 过滤
    urls = dedupe_images(urls, product_url)

    # 按产品名称相关性排序（可读性）
    # 以文件名尾段排序，通常是 1_3/2_3... 的顺序
    urls.sort()
    return urls


def search_urls_from_csv(csv_path: Path, keyword: str, max_items: int) -> List[str]:
    if not csv_path.exists():
        return []

    kw = keyword.strip().lower()
    if not kw:
        return []

    out: List[str] = []
    try:
        with csv_path.open("r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
    except Exception:
        return []

    for r in rows[1:]:
        if not r:
            continue
        text = " ".join(r).lower()
        if kw in text:
            for cell in r:
                if cell.lower().startswith("https://") and "mobileciti" in cell.lower():
                    out.append(cell.strip())
                    break

    seen: Set[str] = set()
    uniq = []
    for u in out:
        if u in seen:
            continue
        seen.add(u)
        uniq.append(u)
        if len(uniq) >= max_items:
            break
    return uniq


def collect_product_urls(args: argparse.Namespace) -> List[str]:
    urls: List[str] = []
    if args.url:
        urls.extend(args.url)

    if args.urls_file:
        p = Path(args.urls_file)
        if p.exists():
            urls.extend([line.strip() for line in p.read_text(encoding="utf-8").splitlines() if line.strip()])

    if args.keyword:
        urls.extend(search_urls_from_csv(Path(args.from_csv), args.keyword, args.max_products))

    seen: Set[str] = set()
    result = []
    for u in urls:
        u = u.strip()
        if not u:
            continue
        if u.startswith("/"):
            u = BASE + u
        try:
            netloc = urlparse(u).netloc
        except Exception:
            netloc = ""
        if "mobileciti" not in netloc:
            continue
        if not u.startswith("http"):
            continue
        u = u.split("#")[0]
        if u in seen:
            continue
        seen.add(u)
        result.append(u)

    return result


def crawl_product(session: requests.Session, product_url: str, product_dir: Path, pause: float) -> List[DownloadRecord]:
    records: List[DownloadRecord] = []
    imgs = extract_product_images(session, product_url)

    if not imgs:
        return [
            DownloadRecord(product_url=product_url, image_url="", local_file="", status="no_images", size=0)
        ]

    product_dir.mkdir(parents=True, exist_ok=True)

    for i, img_url in enumerate(imgs, start=1):
        ext = Path(urlparse(img_url).path).suffix.lower() or ".jpg"
        out_file = product_dir / f"{i:02d}{ext}"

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
                local_file=str(out_file.relative_to(product_dir.parents[1])),
                status=status,
                size=size,
            )
        )
        time.sleep(pause)

    return records


def main() -> int:
    p = argparse.ArgumentParser(description="Mobileciti 产品图片抓取工具")
    p.add_argument("--url", action="append", help="直接传入产品页 URL，可以重复")
    p.add_argument("--urls-file", help="每行一个 URL 的文件")
    p.add_argument("--keyword", help="按关键字从 CSV 中匹配商品（例如 'iPhone 17 Pro Max'）")
    p.add_argument("--from-csv", default="mobileciti-phones.csv", help="关键词匹配的 CSV 文件路径")
    p.add_argument("--max-products", type=int, default=20, help="关键词匹配后最多取前 N 个（默认 20）")
    p.add_argument("--out", default="mobileciti_images", help="输出目录")
    p.add_argument("--pause", type=float, default=0.6, help="请求间隔秒")
    p.add_argument("--retries", type=int, default=2, help="HTTP 重试次数")
    p.add_argument("--timeout", type=int, default=20, help="HTTP 超时（秒）")
    p.add_argument("--ua", default=UA, help="User-Agent")

    args = p.parse_args()

    if not (args.url or args.urls_file or args.keyword):
        p.error("至少需要 --url / --urls-file / --keyword 中任意一个")

    product_urls = collect_product_urls(args)
    if not product_urls:
        print("未找到可处理的产品链接。请检查参数。")
        return 1

    session = make_session(timeout=args.timeout, retries=args.retries, user_agent=args.ua)
    out_dir = Path(args.out)
    images_root = out_dir / "images"
    images_root.mkdir(parents=True, exist_ok=True)
    manifest = out_dir / "manifest.csv"

    all_records: List[DownloadRecord] = []
    for idx, purl in enumerate(product_urls, 1):
        slug = safe_slug_from_url(purl)
        product_dir = images_root / slug

        print(f"[{idx}/{len(product_urls)}] 抓取中: {purl}")
        records = crawl_product(session, purl, product_dir, args.pause)
        all_records.extend(records)

    with manifest.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["product_url", "image_url", "local_file", "status", "size_bytes"])
        for r in all_records:
            w.writerow([r.product_url, r.image_url, r.local_file, r.status, r.size])

    ok = sum(1 for r in all_records if r.status == "ok")
    fail = sum(1 for r in all_records if r.status != "ok" and r.status != "no_images")
    empty = sum(1 for r in all_records if r.status == "no_images")

    print(f"完成。成功={ok}, 失败={fail}, 无图={empty}, 清单={manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
