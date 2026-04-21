# Mobileciti Image Crawler

Interactive Node.js CLI for scraping Mobileciti product data and images from:

- mobile phones
- tablets / eReaders
- laptops / computers

## Features

- interactive terminal mode that stays open for repeated runs
- search by brand or model
- automatic pagination
- resume from saved state after interruption
- images saved by `image/<brand>/<model>/<color>/`
- Excel export with `products`, `features`, `specifications`, and `box_items`
- `update price` command to refresh latest `price`, `currency`, `availability`, and `scraped_at`
- per-query refreshed Excel files plus one combined workbook

## Run

Windows:

```bat
run.bat
```

macOS:

```bash
chmod +x run.command
./run.command
```

Direct:

```bash
npm install
node scrape.js
```

## Commands

```text
brand samsung
model galaxy a57
update price
help
exit
```

## Output

- `image/` downloaded product images
- `output/` generated Excel files
- `.state/` resumable task state and price refresh metadata
