"""Mac mini 上的更新與回滾工具（只用標準函式庫）。

目錄結構（BASE 預設 ~/radiology-report）：

    BASE/
      state.json        {"current": "1.2.0", "previous": "1.1.0"}
      run.sh            launchd 執行它；它讀 state.json，啟動 releases/<current>
      update.command    雙擊更新
      rollback.command  雙擊退回上一版
      releases/<版本>/  程式碼、.venv、.wheels（離線套件）

更新步驟：檢查更新包 → 解壓到 releases/<版本> → 建立 venv、離線安裝套件
→ 跑 pytest -m "not llm" → 切換 state.json → 重啟服務 → 檢查 /health 回報新版本。
切換前失敗：刪掉新版資料夾，服務完全不受影響。切換後健康檢查失敗：自動切回舊版並重啟。

用法：
    python update.py                     自動尋找 ~/Downloads、USB 隨身碟中最新的更新包
    python update.py --bundle 檔案.zip
    python update.py --online [版本]      從 GitHub Release 下載（需要 gh 且 Mac mini 能連 GitHub）
    python update.py --rollback
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BASE = Path.home() / "radiology-report"
LAUNCHD_LABEL = "local.radiology-report"
GITHUB_REPO = "5595qaq/radiology-report"
VERSION_DIR_RE = re.compile(r"^\d+\.\d+\.\d+$")
BUNDLE_RE = re.compile(r"^radiology-report-(\d+\.\d+\.\d+)-[\w.-]+\.zip$")
BASE_SCRIPTS = ("run.sh", "update.command", "rollback.command")
LOCK_NAME = ".update.lock"
KEEP_RELEASES = 3
HEALTH_TIMEOUT = 90  # 秒；含 uvicorn 啟動時間


class UpdateError(Exception):
    """給操作人員看的錯誤訊息（中文、說明下一步）。"""


# ---------- 版本號 ----------

def parse_version(text: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    if not m:
        raise UpdateError(f"版本號格式不對：{text!r}（應為 1.2.3）")
    return tuple(int(x) for x in m.groups())


def current_machine() -> str:
    return platform.machine().lower()


# ---------- 更新包 ----------

@dataclass
class BundleInfo:
    path: Path
    root: str          # zip 內的最上層資料夾
    version: str
    manifest: dict


def read_bundle(path: Path) -> BundleInfo:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            manifests = [n for n in names if n.count("/") == 1 and n.endswith("/manifest.json")]
            if len(manifests) != 1:
                raise UpdateError(f"{path.name} 不是更新包（找不到 manifest.json）")
            root = manifests[0].split("/")[0]
            manifest = json.loads(z.read(manifests[0]))
            try:
                src_version = z.read(f"{root}/src/VERSION").decode().strip()
            except KeyError:
                raise UpdateError(f"{path.name} 缺少 src/VERSION") from None
    except zipfile.BadZipFile:
        raise UpdateError(f"{path.name} 已損壞，請重新下載或複製") from None
    version = manifest.get("version", "")
    parse_version(version)
    if src_version != version:
        raise UpdateError(f"更新包內的版本不一致（manifest {version}，程式 {src_version}）")
    return BundleInfo(path, root, version, manifest)


def find_newest_bundle(dirs, current: str | None) -> Path | None:
    floor = parse_version(current) if current else (-1, -1, -1)
    best, best_v = None, floor
    for d in dirs:
        try:
            entries = list(Path(d).iterdir())
        except OSError:  # 不存在、沒有權限（Time Machine 磁碟、macOS 隱私保護）
            continue
        for p in entries:
            m = BUNDLE_RE.match(p.name)
            if m and parse_version(m.group(1)) > best_v:
                best, best_v = p, parse_version(m.group(1))
    return best


def changelog_section(text: str, version: str) -> str:
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if inside:
                break
            inside = line[3:].strip().lstrip("v") == version
            continue
        if inside:
            out.append(line)
    return "\n".join(out).strip()


# ---------- 狀態檔 ----------

def read_state(base: Path) -> dict:
    p = base / "state.json"
    if not p.exists():
        return {"current": None, "previous": None}
    return json.loads(p.read_text(encoding="utf-8"))


def write_state(base: Path, current: str, previous: str | None) -> None:
    tmp = base / "state.json.tmp"
    tmp.write_text(json.dumps({"current": current, "previous": previous}), encoding="utf-8")
    os.replace(tmp, base / "state.json")  # 原子替換：run.sh 不會讀到寫一半的檔案


# ---------- 會動到系統的步驟（測試時以假物件取代） ----------

class SystemSteps:
    def __init__(self, python: str, health_url: str):
        self.python = python
        self.health_url = health_url

    def target_platform(self) -> dict:
        code = ("import sys,platform,json;print(json.dumps({'python':'%d.%d'%sys.version_info[:2],"
                "'sys_platform':sys.platform,'machine':platform.machine().lower()}))")
        out = subprocess.run([self.python, "-c", code], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def prepare(self, release_dir: Path) -> None:
        _run([self.python, "-m", "venv", str(release_dir / ".venv")], "建立 Python 虛擬環境")
        _run([str(venv_python(release_dir)), "-m", "pip", "install", "--no-index",
              "--find-links", str(release_dir / ".wheels"), "-r", str(release_dir / "requirements.txt")],
             "安裝套件")

    def self_test(self, release_dir: Path) -> None:
        # 測試不受本機設定影響：env.sh 的 ALLOWED_CLIENTS 會讓測試的請求被拒絕
        env = {k: v for k, v in os.environ.items() if k != "ALLOWED_CLIENTS"}
        r = subprocess.run([str(venv_python(release_dir)), "-m", "pytest", "-m", "not llm", "-q"],
                           cwd=release_dir, capture_output=True, text=True, env=env)
        if r.returncode not in (0, 5):  # 5 = 沒有測試
            tail = "\n".join(r.stdout.splitlines()[-15:])
            raise UpdateError(f"新版本的自我測試沒有通過，未更新。\n{tail}")

    def restart(self) -> None:
        r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise UpdateError("無法重啟服務（launchd 尚未設定？見 docs/deploy.md「首次安裝」）\n"
                              + r.stderr.strip())

    def health(self, expected_version: str) -> bool:
        ctx = ssl._create_unverified_context()  # 只連本機 127.0.0.1，自簽憑證也接受
        deadline = time.monotonic() + HEALTH_TIMEOUT
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(self.health_url, timeout=5, context=ctx) as resp:
                    data = json.loads(resp.read())
                if data.get("status") == "ok" and data.get("version") == expected_version:
                    return True
            except (OSError, ValueError):
                pass
            time.sleep(2)
        return False


def health_url(env=os.environ) -> str:
    """與 run.sh 相同：PORT 預設 8000，設定 SSL_CERTFILE 時用 https；RR_HEALTH_URL 可直接指定。"""
    if env.get("RR_HEALTH_URL"):
        return env["RR_HEALTH_URL"]
    scheme = "https" if env.get("SSL_CERTFILE") else "http"
    return f"{scheme}://127.0.0.1:{env.get('PORT') or 8000}/health"


def drafts_url(env=os.environ) -> str:
    """/health/drafts：草稿份數（#16）。這個端點只接受本機連線，所以一律連 127.0.0.1，
    只沿用健康檢查網址的 http／https 與連接埠。"""
    parts = urllib.parse.urlsplit(health_url(env))
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://127.0.0.1{port}/health/drafts"


def active_drafts(url: str) -> int | None:
    """排隊與生成中的草稿份數；服務沒有回應或舊版沒有這個端點時回傳 None。"""
    try:
        ctx = ssl._create_unverified_context()  # 只連本機 127.0.0.1，自簽憑證也接受
        with urllib.request.urlopen(url, timeout=5, context=ctx) as resp:
            data = json.loads(resp.read())
        return int(data["queued"]) + int(data["running"]) + int(data.get("unfetched", 0))
    except Exception:  # 只是提醒用：任何錯誤（含 http.client 的例外）都當成無法確認
        return None


def drafts_warning() -> str:
    """重啟服務會清掉記憶體中的草稿：有人正在等時先提醒。"""
    n = active_drafts(drafts_url())
    if n is None:
        return "（無法確認目前是否有醫師在產生草稿：服務沒有回應或是舊版。建議在沒有人使用時進行。）"
    if not n:
        return ""
    return (f"⚠️ 目前有 {n} 份草稿正在排隊、產生或等醫師取走。服務重新啟動後這些草稿會中斷，醫師需要重新產生；"
            "建議等沒有人使用時再進行。")


def venv_python(release_dir: Path) -> Path:
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return release_dir / ".venv" / sub


def _run(cmd, what: str) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        tail = "\n".join((r.stderr or r.stdout).splitlines()[-15:])
        raise UpdateError(f"{what}失敗，未更新。\n{tail}")


# ---------- 更新流程 ----------

@dataclass
class InstallResult:
    version: str
    previous: str | None
    notes: str
    first_install: bool = False


class Updater:
    def __init__(self, base: Path, steps, log=lambda msg: None, drafts_warning=lambda: "",
                 confirm_restart=lambda warning: True):
        self.base = Path(base)
        self.steps = steps
        self.log = log
        # 安裝與自我測試可能要幾分鐘；切換版本前再查一次，期間有人送出草稿時再問一次是否繼續
        self.drafts_warning = drafts_warning
        self.confirm_restart = confirm_restart
        self.releases = self.base / "releases"

    # 同一時間只能有一個更新在跑
    def _lock(self):
        updater = self

        class _Lock:
            def __enter__(self):
                updater.base.mkdir(parents=True, exist_ok=True)
                try:
                    fd = os.open(updater.base / LOCK_NAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    raise UpdateError(f"另一個視窗正在更新。若確定沒有，刪除 {updater.base / LOCK_NAME} 後再試") from None
                os.close(fd)

            def __exit__(self, *exc):
                (updater.base / LOCK_NAME).unlink(missing_ok=True)

        return _Lock()

    def install(self, bundle_path: Path) -> InstallResult:
        with self._lock():
            return self._install(Path(bundle_path))

    def _install(self, bundle_path: Path) -> InstallResult:
        info = read_bundle(bundle_path)
        state = read_state(self.base)
        current = state["current"]
        if current is not None:
            if info.version == current:
                raise UpdateError(f"已經是 {current} 版，不需要更新")
            if parse_version(info.version) < parse_version(current):
                raise UpdateError(f"更新包 {info.version} 比目前的 {current} 舊；要退回舊版請用 rollback")

        target = self.steps.target_platform()
        for key in ("python", "sys_platform", "machine"):
            if info.manifest.get(key) != target.get(key):
                raise UpdateError(f"更新包與這台電腦不符（{key}：更新包 {info.manifest.get(key)}，"
                                  f"本機 {target.get(key)}），請取得正確的更新包")

        release_dir = self.releases / info.version
        # 要裝的版本若正是上一版（剛退回過），它是唯一的回滾目標：先移開，失敗時還原
        backup = None
        if release_dir.exists():
            if info.version == state["previous"]:
                backup = self.releases / f".{info.version}.previous"
                shutil.rmtree(backup, ignore_errors=True)
                release_dir.rename(backup)
            else:
                shutil.rmtree(release_dir)  # 上次失敗留下的

        def discard_new_release():
            shutil.rmtree(release_dir, ignore_errors=True)
            if backup is not None:
                backup.rename(release_dir)

        self.log(f"解壓縮 {info.version} …")
        try:
            self._extract(info, release_dir)
            self.log("建立虛擬環境、安裝套件 …")
            self.steps.prepare(release_dir)
            self.log("執行自我測試 …")
            self.steps.self_test(release_dir)
            if current is not None:
                warning = self._safe_drafts_warning()
                if warning.startswith("⚠️"):
                    self.log(warning)
                    if not self.confirm_restart(warning):
                        raise UpdateError("已取消更新，服務不受影響。請在沒有人使用時再試")
        except BaseException:
            discard_new_release()
            raise

        write_state(self.base, info.version, current)
        self._copy_base_scripts(release_dir)
        if current is None:
            # 首次安裝：launchd 還沒設定，由人依 docs/deploy.md 啟動服務
            return InstallResult(info.version, None, self._notes(release_dir, info.version), first_install=True)

        self.log("切換版本並重啟服務 …")
        if not self._restart_and_check(info.version):
            self.log(f"新版沒有回應，退回 {current} …")
            write_state(self.base, current, state["previous"])
            self._copy_base_scripts(self.releases / current)
            discard_new_release()
            if self._restart_and_check(current):
                raise UpdateError(f"{info.version} 啟動後沒有回應，已退回 {current}，服務正常。請聯絡開發者")
            raise UpdateError(f"{info.version} 啟動後沒有回應，已切回 {current}，但舊版也沒有回應。"
                              "請立即聯絡開發者（docs/deploy.md「疑難排解」）")

        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        self._prune()
        return InstallResult(info.version, current, self._notes(release_dir, info.version))

    def _safe_drafts_warning(self) -> str:
        try:
            return self.drafts_warning() or ""
        except Exception:
            return ""

    @staticmethod
    def _notes(release_dir: Path, version: str) -> str:
        changelog = release_dir / "CHANGELOG.md"
        if not changelog.exists():
            return ""
        return changelog_section(changelog.read_text(encoding="utf-8"), version)

    def rollback_target(self) -> str:
        state = read_state(self.base)
        current, previous = state["current"], state["previous"]
        if not previous or not (self.releases / previous).is_dir():
            raise UpdateError("沒有可退回的版本")
        if parse_version(previous) > parse_version(current):
            raise UpdateError(f"已經退回過一次，上一版 {previous} 比目前新，不能再退。"
                              f"要回到 {previous} 請重新執行更新")
        return previous

    def rollback(self) -> str:
        with self._lock():
            previous = self.rollback_target()
            current = read_state(self.base)["current"]
            write_state(self.base, previous, current)
            self._copy_base_scripts(self.releases / previous)
            if self._restart_and_check(previous):
                return previous
            write_state(self.base, current, previous)
            self._copy_base_scripts(self.releases / current)
            ok = self._restart_and_check(current)
            raise UpdateError(f"{previous} 啟動後沒有回應，已切回 {current}"
                              + ("，服務正常" if ok else "，但服務仍沒有回應，請立即聯絡開發者"))

    def _restart_and_check(self, version: str) -> bool:
        try:
            self.steps.restart()
        except UpdateError as e:
            self.log(str(e))
            return False
        return self.steps.health(version)

    def _extract(self, info: BundleInfo, release_dir: Path) -> None:
        prefix = f"{info.root}/"
        with tempfile.TemporaryDirectory(dir=self.base) as tmp:
            with zipfile.ZipFile(info.path) as z:
                z.extractall(tmp)  # extractall 會去掉 .. 與絕對路徑
            unpacked = Path(tmp) / prefix
            release_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(unpacked / "src"), release_dir)
            shutil.move(str(unpacked / "wheels"), release_dir / ".wheels")

    def _copy_base_scripts(self, release_dir: Path) -> None:
        for name in BASE_SCRIPTS:
            src = release_dir / "deploy" / name
            if src.exists():
                tmp = self.base / f".{name}.tmp"
                shutil.copyfile(src, tmp)
                tmp.chmod(0o755)
                os.replace(tmp, self.base / name)  # 新 inode；執行中的 bash 繼續讀舊檔

    def _prune(self) -> None:
        state = read_state(self.base)
        keep = {state["current"], state["previous"]}
        versions = sorted((p for p in self.releases.iterdir() if p.is_dir() and VERSION_DIR_RE.match(p.name)),
                          key=lambda p: parse_version(p.name), reverse=True)
        for p in versions[KEEP_RELEASES:]:
            if p.name not in keep:
                shutil.rmtree(p, ignore_errors=True)



# ---------- 命令列 ----------

def download_release(version: str | None, dest: Path) -> Path:
    if shutil.which("gh") is None:
        raise UpdateError("這台電腦沒有安裝 gh，無法線上更新；請改用 USB 更新包")
    pattern = f"radiology-report-*-{sys.platform}-{current_machine()}.zip"
    cmd = ["gh", "release", "download", "--repo", GITHUB_REPO, "--pattern", pattern,
           "--dir", str(dest)]
    if version:
        cmd.insert(3, version if version.startswith("v") else f"v{version}")
    _run(cmd, "從 GitHub 下載更新包")
    found = find_newest_bundle([dest], None)
    if found is None:
        raise UpdateError("GitHub Release 上找不到更新包")
    return found


def search_dirs() -> list[Path]:
    dirs = [Path.home() / "Downloads", Path.home() / "Desktop"]
    try:
        dirs += list(Path("/Volumes").iterdir())
    except OSError:
        pass
    return dirs


def default_python() -> str:
    # 在 venv 中執行時，用建立該 venv 的 Python 3.11 來建新版的 venv
    return os.environ.get("RR_PYTHON") or getattr(sys, "_base_executable", None) or sys.executable


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="胸部 CT 報告草稿系統：更新與回滾")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--bundle", type=Path, help="更新包 zip 的路徑")
    group.add_argument("--online", nargs="?", const="", metavar="版本", help="從 GitHub Release 下載")
    group.add_argument("--rollback", action="store_true", help="退回上一版")
    parser.add_argument("--base", type=Path, default=Path(os.environ.get("RR_BASE", DEFAULT_BASE)))
    parser.add_argument("--yes", action="store_true", help="不詢問直接更新")
    args = parser.parse_args(argv)

    steps = SystemSteps(default_python(), health_url())
    updater = Updater(args.base, steps, log=print, drafts_warning=drafts_warning,
                      confirm_restart=(lambda w: True) if args.yes else (lambda w: _confirm("仍要重新啟動服務嗎？")))

    try:
        current = read_state(args.base)["current"]
        print(f"目前版本：{current or '（尚未安裝）'}")
        if args.rollback:
            previous = updater.rollback_target()
            warning = drafts_warning()
            if warning:
                print(warning)
            if not args.yes and not _confirm(f"要退回 {previous} 版嗎？"):
                return 1
            print(f"✅ 已退回 {updater.rollback()} 版")
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            if args.bundle:
                bundle = args.bundle
            elif args.online is not None:
                bundle = download_release(args.online or None, Path(tmp))
            else:
                bundle = find_newest_bundle(search_dirs(), current)
                if bundle is None:
                    print("找不到比目前更新的更新包。請把 radiology-report-x.y.z-….zip "
                          "放到「下載項目」或插入 USB 隨身碟後再試。")
                    return 1
            print(f"更新包：{bundle}")
            warning = drafts_warning() if current else ""
            if warning:
                print(warning)
            if not args.yes and not _confirm(f"要更新到 {read_bundle(bundle).version} 版嗎？"):
                return 1
            result = updater.install(bundle)
        if result.first_install:
            print(f"\n✅ 已安裝 {result.version} 版。下一步：依 docs/deploy.md「首次安裝」設定 launchd 啟動服務")
        else:
            print(f"\n✅ 已更新到 {result.version} 版（上一版 {result.previous} 保留，可退回）")
        if result.notes:
            print("\n這一版的變更：\n" + result.notes)
        return 0
    except UpdateError as e:
        print(f"\n❌ {e}")
        return 1
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"\n❌ 發生錯誤，未更新：{type(e).__name__}: {e}")
        return 1


def _confirm(question: str) -> bool:
    return input(f"{question} (y/n) ").strip().lower() in ("y", "yes")


if __name__ == "__main__":
    sys.exit(main())
