"""目前程式版本，以專案根目錄的 VERSION 檔為準（發版時修改）。"""

from pathlib import Path

__version__ = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
