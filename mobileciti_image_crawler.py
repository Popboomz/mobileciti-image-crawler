#!/usr/bin/env python3
"""Mobileciti 产品图片与详情抓取脚本。

功能：
1) 支持直接传入一个或多个 product 链接抓取图片
2) 支持从本地 mobileciti CSV 文件按关键字匹配商品链接并抓取
3) 自动提取产品页图片原图链接（含不同分辨率 / 变体图片）
4) 同时抓取 Product Info / Specifications / What's in the box 并生成 CSV
5) 下载到本地并生成 manifest.csv

示例:
  python3 mobileciti_image_crawler.py --url https://www.mobileciti.com.au/alcatel-1-black --out ./mobileciti_images
  python3 mobileciti_image_crawler.py --keyword "iPhone 15 Pro Max" --from-csv mobileciti-phones.csv --out mobileciti-i15pm
  python3 mobileciti_image_crawler.py --urls-file urls.txt --pause 0.8
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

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
    variant_label: str
    image_url: str
    local_file: str
    status: str
    size: int


@dataclass
class VariantBundle:
    product_url: str
    model_name: str
    storage: str
    color: str
    variant_label: str
    image_urls: List[str]
    product_info_rows: List[Tuple[str, str]]
    specification_rows: List[Tuple[str, str, str]]
    whats_in_the_box_rows: List[str]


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


def parse_json_candidates(page_html: str) -> List[str]:
    candidates: List[str] = []
    script_blocks = re.findall(
        r"<script[^>]*type=\"application/ld\\+json\"[^>]*>(.*?)</script>",
        page_html,
        flags=re.I | re.S,
    )
    for block in script_blocks:
        block = block.strip()
        if not block:
            continue
        block = block.replace("&quot;", '"').replace("&apos;", "'")
        block = block.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        try:
            obj = json.loads(block)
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


def parse_script_url_candidates(page_html: str) -> List[str]:
    candidates: List[str] = []
    normalized = page_html.replace("\\/", "/").replace("\\\\/", "/")
    for txt in (page_html, normalized):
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


def parse_html_attr_candidates(page_html: str, page_url: str) -> List[str]:
    attrs: List[str] = []
    attr_re = re.compile(
        r"(?:srcset|src|data-src|data-full|data-original|data-srcset|href)\s*=\s*(?:\"([^\"]+)\"|'([^']+)')",
        flags=re.I,
    )
    for match in attr_re.finditer(page_html):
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


def parse_gallery_images(page_html: str) -> List[str]:
    match = re.search(r'"data"\s*:\s*(\[\{.*?\}\])\s*,\s*"options"', page_html, re.S)
    if not match:
        return []
    try:
        gallery = json.loads(match.group(1))
    except Exception:
        return []

    out: List[str] = []
    for item in gallery:
        if not isinstance(item, dict):
            continue
        full = item.get("full") or item.get("img") or item.get("thumb")
        if isinstance(full, str):
            out.append(full)
    return out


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
        normalized[key] = max(group, key=parse_image_size_score)

    return [normalized[k] for k in sorted(normalized.keys())]


def safe_slug(text: str, limit: int = 120) -> str:
    text = (text or "unknown").strip()
    text = re.sub(r"[\\/:*?\"<>|]+", "_", text)
    text = re.sub(r"\s+", " ", text)
    text = text.replace("&", "and")
    text = re.sub(r"[^a-zA-Z0-9._()\- ]+", "_", text)
    text = text.strip(" ._") or "unknown"
    return text[:limit]


def safe_slug_from_url(url: str, limit: int = 120) -> str:
    p = urlparse(url)
    slug = p.path.strip("/").split("/")[-1] or "product"
    return safe_slug(slug, limit=limit)


def strip_tags(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"</(li|p|div|h\d|tr|table|section|ul|ol)>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    fragment = html.unescape(fragment)
    fragment = fragment.replace("\xa0", " ")
    fragment = re.sub(r"\n{3,}", "\n\n", fragment)
    return fragment.strip()


def clean_cell_text(text: str) -> str:
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_section_html(page_html: str, section_name: str) -> str:
    pattern = rf'<section[^>]+data-scroll-content="{re.escape(section_name)}"[^>]*>(.*?)</section>'
    match = re.search(pattern, page_html, re.I | re.S)
    return match.group(1) if match else ""


def extract_product_info_rows(page_html: str) -> List[Tuple[str, str]]:
    section_html = extract_section_html(page_html, "product-info")
    if not section_html:
        return []

    cms_match = re.search(r'<div class="cms-content">(.*?)</div>\s*</div>', section_html, re.I | re.S)
    fragment = cms_match.group(1) if cms_match else section_html

    fragment = re.sub(r"<style[^>]*>.*?</style>", "", fragment, flags=re.I | re.S)
    fragment = re.sub(r"<script[^>]*>.*?</script>", "", fragment, flags=re.I | re.S)

    rows: List[Tuple[str, str]] = []
    heading = None

    for match in re.finditer(r'<(h[1-6]|p|li)[^>]*>(.*?)</\1>', fragment, re.I | re.S):
        tag = match.group(1).lower()
        inner = match.group(2)
        inner = re.sub(r"<br\s*/?>", "\n", inner, flags=re.I)
        strong_match = re.search(r'^\s*<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>\s*(.*)$', inner, re.I | re.S)
        if strong_match:
            title = clean_cell_text(strong_match.group(1))
            rest = clean_cell_text(strong_match.group(2))
            if title:
                rows.append((normalize_detail_key(title), rest or title))
                continue

        text_value = clean_cell_text(inner)
        if not text_value:
            continue

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            heading = text_value
            continue

        if heading:
            rows.append((normalize_detail_key(heading), text_value))
            heading = None
        else:
            rows.append((f"content_{len(rows)+1:02d}", text_value))

    return rows


def extract_specification_rows(page_html: str) -> List[Tuple[str, str, str]]:
    section_html = extract_section_html(page_html, "specification")
    if not section_html:
        return []

    rows: List[Tuple[str, str, str]] = []
    table_iter = re.finditer(r'<table[^>]*>(.*?)</table>', section_html, re.I | re.S)
    for table_match in table_iter:
        table_html = table_match.group(1)
        head_match = re.search(r'<thead>.*?<td[^>]*colspan="2"[^>]*>(.*?)</td>.*?</thead>', table_html, re.I | re.S)
        section_title = clean_cell_text(head_match.group(1)) if head_match else "Specifications"
        for row_match in re.finditer(r'<tr>(.*?)</tr>', table_html, re.I | re.S):
            row_html = row_match.group(1)
            label_match = re.search(r'<th[^>]*>(.*?)</th>', row_html, re.I | re.S)
            value_match = re.search(r'<td[^>]*>(.*?)</td>', row_html, re.I | re.S)
            if not label_match or not value_match:
                continue
            label = clean_cell_text(label_match.group(1))
            value = clean_cell_text(value_match.group(1))
            if label or value:
                rows.append((section_title, label, value))
    return rows


def extract_whats_in_the_box_rows(page_html: str) -> List[str]:
    section_html = extract_section_html(page_html, "whatinthebox")
    if not section_html:
        return []

    items = re.findall(r'<li[^>]*>(.*?)</li>', section_html, re.I | re.S)
    if items:
        return [clean_cell_text(item) for item in items if clean_cell_text(item)]

    text = strip_tags(section_html)
    return [line.strip(" -\t") for line in text.splitlines() if line.strip()]


def parse_swatch_json_config(page_html: str) -> Optional[dict]:
    idx = page_html.find('"Magento_Swatches/js/swatch-renderer"')
    if idx == -1:
        return None
    start = page_html.find('"jsonConfig":', idx)
    if start == -1:
        return None
    brace_start = page_html.find('{', start)
    if brace_start == -1:
        return None

    depth = 0
    in_string = False
    escaped = False
    for pos in range(brace_start, len(page_html)):
        ch = page_html[pos]
        if in_string:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(page_html[brace_start : pos + 1])
                except Exception:
                    return None
    return None


def extract_variant_bundles(page_html: str, product_url: str) -> List[VariantBundle]:
    base_product_info = extract_product_info_rows(page_html)
    base_specifications = extract_specification_rows(page_html)
    base_whats_in_box = extract_whats_in_the_box_rows(page_html)

    heading_match = re.search(r'<h1[^>]*class="page-title"[^>]*>(.*?)</h1>', page_html, re.I | re.S)
    page_title_match = re.search(r'<title>(.*?)</title>', page_html, re.I | re.S)
    page_title = clean_cell_text(heading_match.group(1)) if heading_match else (clean_cell_text(page_title_match.group(1)) if page_title_match else safe_slug_from_url(product_url))
    page_title = re.sub(r"\s*\|\s*Mobileciti(?:\s+Online)?$", "", page_title, flags=re.I).strip() or page_title

    swatch_cfg = parse_swatch_json_config(page_html)
    base_images = dedupe_images(
        parse_gallery_images(page_html)
        + parse_json_candidates(page_html)
        + parse_script_url_candidates(page_html)
        + parse_html_attr_candidates(page_html, product_url),
        product_url,
    )

    if not swatch_cfg:
        return [
            VariantBundle(
                product_url=product_url,
                model_name=page_title,
                storage="",
                color="",
                variant_label=page_title,
                image_urls=base_images,
                product_info_rows=base_product_info,
                specification_rows=base_specifications,
                whats_in_the_box_rows=base_whats_in_box,
            )
        ]

    attributes = swatch_cfg.get("attributes") or {}
    option_id_to_label: Dict[str, str] = {}
    option_id_to_code: Dict[str, str] = {}
    for attr in attributes.values():
        code = str(attr.get("code") or "")
        for option in attr.get("options") or []:
            option_id = str(option.get("id") or "")
            if option_id:
                option_id_to_label[option_id] = str(option.get("label") or "")
                option_id_to_code[option_id] = code

    product_index = swatch_cfg.get("index") or {}
    images_by_product = swatch_cfg.get("images") or {}

    bundles: List[VariantBundle] = []
    for product_id, selected_options in product_index.items():
        color = ""
        storage = ""
        if isinstance(selected_options, dict):
            for _, option_id in selected_options.items():
                option_id = str(option_id)
                label = option_id_to_label.get(option_id, "")
                code = option_id_to_code.get(option_id, "")
                if code == "color":
                    color = label
                elif code == "storage":
                    storage = label

        variant_parts = [part for part in [page_title, storage, color] if part]
        variant_label = " - ".join(variant_parts) if variant_parts else page_title

        variant_images_raw: List[str] = []
        for item in images_by_product.get(str(product_id), []):
            if not isinstance(item, dict):
                continue
            full = item.get("full") or item.get("img") or item.get("thumb")
            if isinstance(full, str):
                variant_images_raw.append(full)
        variant_images = dedupe_images(variant_images_raw or base_images, product_url)

        bundles.append(
            VariantBundle(
                product_url=product_url,
                model_name=page_title,
                storage=storage,
                color=color,
                variant_label=variant_label,
                image_urls=variant_images,
                product_info_rows=base_product_info,
                specification_rows=base_specifications,
                whats_in_the_box_rows=base_whats_in_box,
            )
        )

    return bundles or [
        VariantBundle(
            product_url=product_url,
            model_name=page_title,
            storage="",
            color="",
            variant_label=page_title,
            image_urls=base_images,
            product_info_rows=base_product_info,
            specification_rows=base_specifications,
            whats_in_the_box_rows=base_whats_in_box,
        )
    ]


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


def normalize_detail_key(text: str) -> str:
    text = (text or "").strip()
    text = text.lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "content"


def write_details_csv(product_dir: Path, bundles: List[VariantBundle]) -> None:
    details_csv = product_dir / "details.csv"

    all_dynamic_keys = []
    seen_keys = set()
    rows = []

    for bundle in bundles:
        row = {
            "product_url": bundle.product_url,
            "model_name": bundle.model_name,
            "variant_label": bundle.variant_label,
            "color": bundle.color,
            "storage": bundle.storage,
        }

        for section, field, value in bundle.specification_rows:
            key = normalize_detail_key(field)
            if key in {"product_url", "model_name", "variant_label", "color", "storage"}:
                key = f"spec_{key}"
            row[key] = value
            if key not in seen_keys:
                seen_keys.add(key)
                all_dynamic_keys.append(key)

        for info_key, content in bundle.product_info_rows:
            key = normalize_detail_key(info_key)
            if key in row and row.get(key):
                row[key] = f"{row[key]}\n{content}"
            else:
                row[key] = content
            if key not in seen_keys:
                seen_keys.add(key)
                all_dynamic_keys.append(key)

        for idx, content in enumerate(bundle.whats_in_the_box_rows, start=1):
            key = f"in_the_box_{idx:02d}"
            row[key] = content
            if key not in seen_keys:
                seen_keys.add(key)
                all_dynamic_keys.append(key)

        rows.append(row)

    headers = ["product_url", "model_name", "variant_label", "color", "storage"] + all_dynamic_keys

    with details_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)


def crawl_product(session: requests.Session, product_url: str, images_root: Path, pause: float) -> List[DownloadRecord]:
    page_html = fetch_html(session, product_url)
    if not page_html:
        return [DownloadRecord(product_url=product_url, variant_label="", image_url="", local_file="", status="fetch_failed", size=0)]

    bundles = extract_variant_bundles(page_html, product_url)
    all_records: List[DownloadRecord] = []

    product_dir_name = safe_slug(bundles[0].model_name) if bundles and bundles[0].model_name else safe_slug_from_url(product_url)
    product_dir = images_root / product_dir_name
    product_dir.mkdir(parents=True, exist_ok=True)

    if bundles:
        write_details_csv(product_dir, bundles)

    color_counts = sum(1 for bundle in bundles if bundle.color)

    for bundle in bundles:
        if color_counts > 1 and bundle.color:
            target_dir = product_dir / safe_slug(bundle.color)
        else:
            target_dir = product_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        if not bundle.image_urls:
            all_records.append(
                DownloadRecord(
                    product_url=product_url,
                    variant_label=bundle.variant_label,
                    image_url="",
                    local_file="",
                    status="no_images",
                    size=0,
                )
            )
            continue

        for i, img_url in enumerate(bundle.image_urls, start=1):
            ext = Path(urlparse(img_url).path).suffix.lower() or ".jpg"
            out_file = target_dir / f"{i:02d}{ext}"
            try:
                size = download_image(session, img_url, out_file)
                status = "ok"
            except Exception as e:
                size = 0
                status = f"fail: {e}"

            all_records.append(
                DownloadRecord(
                    product_url=product_url,
                    variant_label=bundle.variant_label,
                    image_url=img_url,
                    local_file=str(out_file.relative_to(images_root.parent)),
                    status=status,
                    size=size,
                )
            )
            time.sleep(pause)

    return all_records


def main() -> int:
    p = argparse.ArgumentParser(description="Mobileciti 产品图片抓取工具")
    p.add_argument("--url", action="append", help="直接传入产品页 URL，可以重复")
    p.add_argument("--urls-file", help="每行一个 URL 的文件")
    p.add_argument("--keyword", help="按关键字从 CSV 中匹配商品（例如 'iPhone 15 Pro Max'）")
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
        print(f"[{idx}/{len(product_urls)}] 抓取中: {purl}")
        records = crawl_product(session, purl, images_root, args.pause)
        all_records.extend(records)

    with manifest.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["product_url", "variant_label", "image_url", "local_file", "status", "size_bytes"])
        for r in all_records:
            w.writerow([r.product_url, r.variant_label, r.image_url, r.local_file, r.status, r.size])

    ok = sum(1 for r in all_records if r.status == "ok")
    fail = sum(1 for r in all_records if r.status not in {"ok", "no_images"})
    empty = sum(1 for r in all_records if r.status == "no_images")
    print(f"完成。成功={ok}, 失败={fail}, 无图={empty}, 清单={manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
