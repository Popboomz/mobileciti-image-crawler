#!/bin/bash
cd "$(dirname "$0")" || exit 1
export PYTHONIOENCODING=utf-8

if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3。"
  echo "请先安装 Python 3。"
  read -r -p "按回车关闭..."
  exit 1
fi

if ! python3 -c "import requests" >/dev/null 2>&1; then
  echo "正在安装依赖 requests..."
  python3 -m pip install requests
  if [ $? -ne 0 ]; then
    echo "requests 安装失败，请检查网络或 Python 环境。"
    read -r -p "按回车关闭..."
    exit 1
  fi
fi

python3 "$(dirname "$0")/mobileciti_image_crawler.py"
read -r -p "按回车关闭..."
