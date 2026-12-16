"""FastAPI 進入點。"""

from fastapi import FastAPI

from app.version import __version__

app = FastAPI(title="胸部 CT 報告草稿", version=__version__)


@app.get("/health")
def health() -> dict:
    """運作狀態與版本號：更新後的健康檢查與畫面顯示版本使用。"""
    return {"status": "ok", "version": __version__}
