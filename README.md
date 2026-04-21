# mobileciti-image-crawler

一个用于抓取 `mobileciti.com.au` 产品页图片的脚本。

## 快速开始

```bash
python3 mobileciti_image_crawler.py --url https://www.mobileciti.com.au/apple-iphone-17-pro-max-512gb-deep-blue --out ./mobileciti_images
```

## 关键参数

- `--url` 直接传入一个或多个产品页链接
- `--urls-file` 从文件读取多个 URL（每行一个）
- `--keyword` 按关键词从 CSV 中匹配商品链接
- `--from-csv` 关键词检索用的 CSV（默认 `mobileciti-phones.csv`）
- `--max-products` 匹配后最多抓取数量（默认 20）
- `--out` 输出目录，默认 `mobileciti_images`
- `--pause` 请求间隔秒，默认 0.6

## 输出

- `images/` 图片文件目录
- `manifest.csv` 抓取清单与状态
