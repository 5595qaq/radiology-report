"""FastAPI 進入點：API 與 web/ 的單頁網頁。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.version import __version__

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="胸部 CT 報告草稿", version=__version__)


@app.get("/health")
def health() -> dict:
    """運作狀態與版本號：更新後的健康檢查與畫面顯示版本使用。"""
    return {"status": "ok", "version": __version__}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    # no-cache：更新後瀏覽器要重新確認，不沿用舊網頁
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


# 其他靜態檔（之後的 JS、CSS）放在 /static，不接管其他路徑，之後新增的 API 路由不受順序影響。
# check_dir=False：web/ 缺少時只有網頁失效，/health 照常運作（更新程式靠它判斷是否回滾）。
app.mount("/static", StaticFiles(directory=WEB_DIR, check_dir=False), name="static")
