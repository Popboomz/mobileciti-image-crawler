# mobileciti-image-crawler

一个轻量的终端版 Mobileciti 图片爬虫。

当前仓库提供：

- 终端交互式主程序
- Windows 双击启动入口
- Mac 双击启动入口
- 图片按型号归档保存
- `manifest.csv` 断点续爬

## 文件说明

- `mobileciti_image_crawler.py`
  主程序
- `mobileciti_windows.bat`
  Windows 双击启动文件
- `mobileciti_mac.command`
  Mac 双击启动文件
- `Mac使用说明.txt`
  Mac 中文使用说明

## 最简单用法

Windows：

- 双击 `mobileciti_windows.bat`

macOS：

- 第一次先执行一次：

```bash
chmod +x mobileciti_mac.command
```

- 之后双击 `mobileciti_mac.command`

终端手动运行：

```bash
python3 mobileciti_image_crawler.py
```

## 交互方式

启动后，终端会提示：

```text
请输入品牌或型号，直接回车退出:
```

你可以直接输入：

- `Samsung`
- `Apple`
- `iPhone 17 Pro Max`

一个任务完成后，程序不会自动关闭，可以继续输入下一个任务。

## 保存位置

默认保存到仓库根目录：

```text
image/
manifest.csv
```

图片结构示例：

```text
image/
  apple_iphone_17_pro_max/
    apple-iphone-17-pro-max-512gb-deep-blue_01.jpg
    apple-iphone-17-pro-max-512gb-deep-blue_02.jpg
```

也就是说：

- `image/` 固定在根目录
- 每个型号一个文件夹
- 图片直接放在对应型号文件夹里
- 文件名前缀带产品 slug，避免不同商品互相覆盖

## 依赖

```bash
python3 -m pip install -r requirements.txt
```

当前依赖只有：

- `requests`

## 续爬机制

程序会读取根目录下的 `manifest.csv`：

- 已成功完成的商品会自动跳过
- 上次失败或未完成的商品会继续抓

如果你想强制重跑，可以使用：

```bash
python3 mobileciti_image_crawler.py --fresh
```
