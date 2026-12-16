"""產生離線更新包 radiology-report-<版本>-<平台>-<CPU>.zip（只用標準函式庫）。

要在與 Mac mini 相同的平台與 Python 版本上執行（GitHub Actions 的 macOS runner，
或 Mac mini 本機），因為套件的 wheel 依平台而不同。

    python deploy/make_bundle.py [--out dist]

zip 內容：
    radiology-report-<版本>/
      manifest.json   版本、Python 版本、平台、CPU
      src/            git archive HEAD（已 commit 的檔案）
      wheels/         requirements.txt 的所有套件，供離線安裝
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploy.update import UpdateError, parse_version  # noqa: E402


def this_platform() -> dict:
    return {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "sys_platform": sys.platform, "machine": platform.machine().lower()}


def build_bundle(src: Path, wheels: Path, out: Path, platform_info: dict) -> Path:
    version = (src / "VERSION").read_text(encoding="utf-8").strip()
    parse_version(version)
    if version.startswith("v"):
        raise UpdateError("VERSION 不要加 v")
    root = f"radiology-report-{version}"
    manifest = {"version": version, **{k: platform_info[k] for k in ("python", "sys_platform", "machine")}}
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{root}-{manifest['sys_platform']}-{manifest['machine']}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{root}/manifest.json", json.dumps(manifest, indent=2))
        for folder, name in ((src, "src"), (wheels, "wheels")):
            z.writestr(f"{root}/{name}/", "")
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, f"{root}/{name}/{f.relative_to(folder).as_posix()}")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="產生離線更新包")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)

    if subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip():
        print("工作目錄有未 commit 的變更；更新包只包含已 commit 的內容", file=sys.stderr)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        archive = tmp / "src.tar"
        subprocess.run(["git", "archive", "--format=tar", "-o", str(archive), "HEAD"], cwd=ROOT, check=True)
        src = tmp / "src"
        with tarfile.open(archive) as t:
            if hasattr(tarfile, "data_filter"):  # Python 3.11.4 起
                t.extractall(src, filter="data")
            else:
                t.extractall(src)
        wheels = tmp / "wheels"
        subprocess.run([sys.executable, "-m", "pip", "download", "--only-binary=:all:", "-d", str(wheels),
                        "-r", str(src / "requirements.txt")], check=True)
        path = build_bundle(src, wheels, args.out, this_platform())
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
