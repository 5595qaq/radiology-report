"""deploy/update.py（更新與回滾）與 deploy/make_bundle.py（離線更新包）的測試。

建立虛擬環境、安裝套件、重啟服務、健康檢查這些會動到系統的步驟以假物件取代；
解壓縮、檢查更新包、切換版本、回滾、清理舊版用真的檔案在 tmp_path 測。
"""

import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from deploy import update
from deploy.make_bundle import build_bundle

HERE = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "sys_platform": sys.platform, "machine": update.current_machine()}


# ---------- 測試用的工具 ----------

def make_src(tmp_path: Path, version: str, changelog: str = "") -> Path:
    src = tmp_path / f"src-{version}"
    (src / "app").mkdir(parents=True, exist_ok=True)
    (src / "app" / "__init__.py").write_text("")
    (src / "VERSION").write_text(version + "\n")
    (src / "requirements.txt").write_text("")
    (src / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return src


def make_bundle(tmp_path: Path, version: str, changelog: str = "", **manifest_override) -> Path:
    src = make_src(tmp_path, version, changelog)
    wheels = tmp_path / f"wheels-{version}"
    wheels.mkdir(exist_ok=True)
    (wheels / "fake-1.0-py3-none-any.whl").write_bytes(b"x")
    out = tmp_path / "dist"
    return build_bundle(src, wheels, out, platform_info={**HERE, **manifest_override})


class FakeSteps:
    """取代真的系統操作，並記錄被呼叫的順序。"""

    def __init__(self, *, prepare_ok=True, self_test_ok=True, healthy=True):
        self.calls = []
        self.prepare_ok = prepare_ok
        self.self_test_ok = self_test_ok
        self.healthy = healthy  # True／False，或一個 version -> bool 的函式

    def target_platform(self):
        return dict(HERE)

    def prepare(self, release_dir: Path):
        self.calls.append(("prepare", release_dir.name))
        if not self.prepare_ok:
            raise update.UpdateError("安裝套件失敗")

    def self_test(self, release_dir: Path):
        self.calls.append(("self_test", release_dir.name))
        if not self.self_test_ok:
            raise update.UpdateError("自我測試失敗")

    def restart(self):
        self.calls.append(("restart",))

    def health(self, expected_version: str) -> bool:
        self.calls.append(("health", expected_version))
        if callable(self.healthy):
            return self.healthy(expected_version)
        return self.healthy


def install(tmp_path, base, version, steps=None, **kw):
    steps = steps or FakeSteps()
    bundle = make_bundle(tmp_path, version, **kw)
    result = update.Updater(base, steps).install(bundle)
    return result, steps


@pytest.fixture
def base(tmp_path):
    b = tmp_path / "home"
    b.mkdir()
    return b


# ---------- 版本號 ----------

def test_parse_version_compares_numerically():
    assert update.parse_version("0.10.0") > update.parse_version("0.9.1")
    assert update.parse_version("v1.2.3") == (1, 2, 3)
    with pytest.raises(update.UpdateError):
        update.parse_version("1.2")


# ---------- 更新包 ----------

def test_bundle_round_trip(tmp_path):
    bundle = make_bundle(tmp_path, "1.2.0")
    assert bundle.name == f"radiology-report-1.2.0-{sys.platform}-{HERE['machine']}.zip"
    info = update.read_bundle(bundle)
    assert info.version == "1.2.0"
    assert info.manifest["python"] == HERE["python"]


def test_bundle_rejects_missing_manifest(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("radiology-report-1.0.0/src/VERSION", "1.0.0\n")
    with pytest.raises(update.UpdateError, match="manifest"):
        update.read_bundle(bad)


def test_bundle_rejects_version_mismatch(tmp_path):
    bundle = make_bundle(tmp_path, "1.2.0")
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(bundle) as zin, zipfile.ZipFile(tampered, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item)
            if item.filename.endswith("src/VERSION"):
                data = b"9.9.9\n"
            zout.writestr(item, data)
    with pytest.raises(update.UpdateError, match="版本"):
        update.read_bundle(tampered)


def test_build_bundle_refuses_version_with_wrong_format(tmp_path):
    src = make_src(tmp_path, "1.2")
    wheels = tmp_path / "w"
    wheels.mkdir()
    with pytest.raises(update.UpdateError):
        build_bundle(src, wheels, tmp_path / "dist", platform_info=HERE)


# ---------- 安裝與切換 ----------

def test_first_install_sets_current(tmp_path, base):
    result, steps = install(tmp_path, base, "1.0.0")
    assert result.version == "1.0.0"
    assert update.read_state(base) == {"current": "1.0.0", "previous": None}
    assert (base / "releases" / "1.0.0" / "VERSION").exists()
    assert (base / "releases" / "1.0.0" / ".wheels" / "fake-1.0-py3-none-any.whl").exists()
    # 首次安裝時 launchd 還沒設定，只安裝不重啟（見 docs/deploy.md「首次安裝」）
    assert [c[0] for c in steps.calls] == ["prepare", "self_test"]
    assert result.first_install


def test_upgrade_restarts_and_checks_health(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    result, steps = install(tmp_path, base, "1.1.0")
    assert [c[0] for c in steps.calls] == ["prepare", "self_test", "restart", "health"]
    assert steps.calls[-1] == ("health", "1.1.0")
    assert not result.first_install


def test_upgrade_records_previous(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    assert update.read_state(base) == {"current": "1.1.0", "previous": "1.0.0"}


def test_repo_has_base_scripts():
    deploy_dir = Path(update.__file__).parent
    for name in update.BASE_SCRIPTS:
        assert (deploy_dir / name).exists(), name


def test_copies_scripts_from_release(tmp_path, base):
    src = make_src(tmp_path, "1.0.0")
    (src / "deploy").mkdir()
    for name in update.BASE_SCRIPTS:
        (src / "deploy" / name).write_text("#!/bin/bash\necho " + name + "\n")
    wheels = tmp_path / "w"
    wheels.mkdir()
    bundle = build_bundle(src, wheels, tmp_path / "dist", platform_info=HERE)
    update.Updater(base, FakeSteps()).install(bundle)
    for name in update.BASE_SCRIPTS:
        assert (base / name).read_text().endswith(name + "\n")


def test_same_version_refused(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps()
    with pytest.raises(update.UpdateError, match="已經是"):
        install(tmp_path, base, "1.0.0", steps=steps)
    assert steps.calls == []


def test_older_version_refused(tmp_path, base):
    install(tmp_path, base, "1.1.0")
    with pytest.raises(update.UpdateError, match="比目前"):
        install(tmp_path, base, "1.0.0")
    assert update.read_state(base)["current"] == "1.1.0"


def test_platform_mismatch_refused_before_anything(tmp_path, base):
    steps = FakeSteps()
    with pytest.raises(update.UpdateError, match="不符"):
        install(tmp_path, base, "1.0.0", steps=steps, machine="some-other-cpu")
    assert steps.calls == []
    assert not (base / "releases" / "1.0.0").exists()


@pytest.mark.parametrize("failing", ["prepare_ok", "self_test_ok"])
def test_failure_before_switch_keeps_current_and_does_not_restart(tmp_path, base, failing):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps(**{failing: False})
    with pytest.raises(update.UpdateError):
        install(tmp_path, base, "1.1.0", steps=steps)
    assert update.read_state(base) == {"current": "1.0.0", "previous": None}
    assert ("restart",) not in steps.calls
    assert not (base / "releases" / "1.1.0").exists()


def test_health_failure_rolls_back(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps(healthy=lambda v: v == "1.0.0")  # 新版起不來，舊版正常
    with pytest.raises(update.UpdateError, match="已退回 1.0.0"):
        install(tmp_path, base, "1.1.0", steps=steps)
    assert update.read_state(base) == {"current": "1.0.0", "previous": None}
    assert steps.calls[-2:] == [("restart",), ("health", "1.0.0")]
    # 失敗的新版要刪除，否則版本號最高的它會在清理時擠掉真正要保留的版本
    assert not (base / "releases" / "1.1.0").exists()


def test_rollback_after_failed_rollback_says_so(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps(healthy=False)
    with pytest.raises(update.UpdateError, match="舊版也沒有回應"):
        install(tmp_path, base, "1.1.0", steps=steps)


def test_reinstall_after_leftover_release_dir(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    leftover = base / "releases" / "1.1.0"
    leftover.mkdir()
    (leftover / "junk").write_text("x")
    install(tmp_path, base, "1.1.0")
    assert not (leftover / "junk").exists()
    assert update.read_state(base)["current"] == "1.1.0"


def test_lock_prevents_concurrent_update(tmp_path, base):
    (base / update.LOCK_NAME).write_text("")
    with pytest.raises(update.UpdateError, match="正在更新"):
        install(tmp_path, base, "1.0.0")


def test_lock_released_after_failure(tmp_path, base):
    with pytest.raises(update.UpdateError):
        install(tmp_path, base, "1.0.0", steps=FakeSteps(prepare_ok=False))
    assert not (base / update.LOCK_NAME).exists()


# ---------- 手動回滾 ----------

def test_manual_rollback_swaps_versions(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    steps = FakeSteps()
    version = update.Updater(base, steps).rollback()
    assert version == "1.0.0"
    assert update.read_state(base) == {"current": "1.0.0", "previous": "1.1.0"}
    assert steps.calls == [("restart",), ("health", "1.0.0")]


def test_manual_rollback_without_previous(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    with pytest.raises(update.UpdateError, match="沒有可退回"):
        update.Updater(base, FakeSteps()).rollback()


def test_manual_rollback_unhealthy_restores(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    steps = FakeSteps(healthy=lambda v: v == "1.1.0")
    with pytest.raises(update.UpdateError):
        update.Updater(base, steps).rollback()
    assert update.read_state(base)["current"] == "1.1.0"


# ---------- 清理舊版 ----------

def test_prune_keeps_recent_releases(tmp_path, base):
    for v in ["1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"]:
        install(tmp_path, base, v)
    kept = sorted(p.name for p in (base / "releases").iterdir())
    assert kept == ["1.2.0", "1.3.0", "1.4.0"]


def test_prune_never_removes_previous(tmp_path, base):
    for v in ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]:
        install(tmp_path, base, v)
    update.Updater(base, FakeSteps()).rollback()  # current 1.2.0, previous 1.3.0
    install(tmp_path, base, "1.4.0")              # current 1.4.0, previous 1.2.0
    kept = sorted(p.name for p in (base / "releases").iterdir())
    assert "1.2.0" in kept and "1.4.0" in kept


# ---------- 找更新包、更新說明 ----------

def test_find_bundles_picks_newest_above_current(tmp_path):
    d1, d2 = tmp_path / "Downloads", tmp_path / "USB"
    d1.mkdir(), d2.mkdir()
    for d, v in [(d1, "1.0.0"), (d1, "1.2.0"), (d2, "1.10.0"), (d2, "0.9.0")]:
        (d / f"radiology-report-{v}-darwin-arm64.zip").write_bytes(b"")
    (d2 / "other.zip").write_bytes(b"")
    found = update.find_newest_bundle([d1, d2, tmp_path / "missing"], current="1.0.0")
    assert found.name == "radiology-report-1.10.0-darwin-arm64.zip"
    assert update.find_newest_bundle([d1], current="1.2.0") is None


def test_changelog_section():
    text = "# 更新說明\n\n## 1.1.0\n\n- 修正 A\n- 新增 B\n\n## 1.0.0\n\n- 第一版\n"
    assert update.changelog_section(text, "1.1.0") == "- 修正 A\n- 新增 B"
    assert update.changelog_section(text, "1.0.0") == "- 第一版"
    assert update.changelog_section(text, "2.0.0") == ""


def test_install_returns_changelog(tmp_path, base):
    result, _ = install(tmp_path, base, "1.0.0", changelog="## 1.0.0\n\n- 第一版\n")
    assert result.notes == "- 第一版"


# ---------- 啟動腳本讀的 state.json ----------

def test_state_file_is_plain_json(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    assert json.loads((base / "state.json").read_text()) == {"current": "1.0.0", "previous": None}


# ---------- code review 後補上的情境 ----------

def test_base_scripts_replaced_not_rewritten_in_place(tmp_path, base):
    """update.command 正在被 bash 執行時，要換成新檔（新 inode），不可原地覆寫。"""
    def bundle_with_scripts(version):
        src = make_src(tmp_path, version)
        (src / "deploy").mkdir(exist_ok=True)
        for name in update.BASE_SCRIPTS:
            (src / "deploy" / name).write_text(f"# {version}\n")
        wheels = tmp_path / f"w-{version}"
        wheels.mkdir(exist_ok=True)
        return build_bundle(src, wheels, tmp_path / "dist", platform_info=HERE)

    updater = update.Updater(base, FakeSteps())
    updater.install(bundle_with_scripts("1.0.0"))
    with open(base / "update.command") as running:  # 模擬 bash 正在讀
        before = os.fstat(running.fileno()).st_ino
        if os.name == "nt":
            running.close()  # Windows 不允許替換開啟中的檔案；只比對 inode
        updater.install(bundle_with_scripts("1.1.0"))
        if os.name != "nt":
            assert running.read() == "# 1.0.0\n"
    assert (base / "update.command").read_text() == "# 1.1.0\n"
    if before:
        assert os.stat(base / "update.command").st_ino != before


@pytest.mark.parametrize("env, url", [
    ({}, "http://127.0.0.1:8000/health"),
    ({"PORT": "8443"}, "http://127.0.0.1:8443/health"),
    ({"PORT": "8443", "SSL_CERTFILE": "/c.pem"}, "https://127.0.0.1:8443/health"),
    ({"PORT": "8443", "RR_HEALTH_URL": "http://x/health"}, "http://x/health"),
])
def test_health_url_follows_env(env, url):
    assert update.health_url(env) == url


def test_failed_reinstall_of_previous_keeps_rollback_target(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    update.Updater(base, FakeSteps()).rollback()  # current 1.0.0, previous 1.1.0
    with pytest.raises(update.UpdateError):
        install(tmp_path, base, "1.1.0", steps=FakeSteps(self_test_ok=False))
    assert update.read_state(base) == {"current": "1.0.0", "previous": "1.1.0"}
    assert (base / "releases" / "1.1.0" / "VERSION").exists()


def test_failed_switch_to_previous_version_keeps_rollback_target(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    update.Updater(base, FakeSteps()).rollback()
    steps = FakeSteps(healthy=lambda v: v == "1.0.0")
    with pytest.raises(update.UpdateError, match="已退回 1.0.0"):
        install(tmp_path, base, "1.1.0", steps=steps)
    assert update.read_state(base) == {"current": "1.0.0", "previous": "1.1.0"}
    assert (base / "releases" / "1.1.0" / "VERSION").exists()


def test_successful_reinstall_of_previous(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    update.Updater(base, FakeSteps()).rollback()
    install(tmp_path, base, "1.1.0")
    assert update.read_state(base) == {"current": "1.1.0", "previous": "1.0.0"}
    assert not any(p.name.startswith(".") for p in (base / "releases").iterdir())


def test_rollback_refuses_to_go_forward(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")
    update.Updater(base, FakeSteps()).rollback()  # 已退回 1.0.0，previous 是較新的 1.1.0
    steps = FakeSteps()
    with pytest.raises(update.UpdateError, match="比目前新"):
        update.Updater(base, steps).rollback()
    assert steps.calls == []
    assert update.read_state(base)["current"] == "1.0.0"


def test_find_bundles_skips_unreadable_dirs(tmp_path, monkeypatch):
    good = tmp_path / "good"
    good.mkdir()
    (good / "radiology-report-1.0.0-darwin-arm64.zip").write_bytes(b"")
    locked = tmp_path / "locked"
    locked.mkdir()
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == locked:
            raise PermissionError("Operation not permitted")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    assert update.find_newest_bundle([locked, good], None).parent == good


def test_main_reports_missing_bundle_without_traceback(tmp_path, capsys):
    code = update.main(["--base", str(tmp_path), "--bundle", str(tmp_path / "typo.zip"), "--yes"])
    assert code == 1
    assert "❌" in capsys.readouterr().out


def test_main_reports_corrupt_state_without_traceback(tmp_path, capsys):
    (tmp_path / "state.json").write_text("{not json")
    code = update.main(["--base", str(tmp_path), "--rollback", "--yes"])
    assert code == 1
    assert "❌" in capsys.readouterr().out


def test_main_rollback_without_previous_does_not_ask(tmp_path, base, capsys, monkeypatch):
    install(tmp_path, base, "1.0.0")
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("不應詢問"))
    assert update.main(["--base", str(base), "--rollback"]) == 1
    assert "沒有可退回" in capsys.readouterr().out


# ---------- 更新會中斷記憶體中的草稿（#16） ----------

def _installed_two_versions(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    install(tmp_path, base, "1.1.0")


def test_drafts_url_follows_health_url():
    assert update.drafts_url({}) == "http://127.0.0.1:8000/health/drafts"
    assert update.drafts_url({"SSL_CERTFILE": "c", "PORT": "9443"}) == "https://127.0.0.1:9443/health/drafts"
    # 端點只接受本機連線：即使健康檢查網址寫主機名稱，也連 127.0.0.1
    assert update.drafts_url({"RR_HEALTH_URL": "https://macmini.local:8443/health"}) == \
        "https://127.0.0.1:8443/health/drafts"


def test_active_drafts_unreachable_service_is_none():
    assert update.active_drafts("http://127.0.0.1:9/health/drafts") is None


@pytest.mark.parametrize("answer,code", [("n", 1), ("y", 0)])
def test_rollback_warns_about_active_drafts(tmp_path, base, capsys, monkeypatch, answer, code):
    _installed_two_versions(tmp_path, base)
    monkeypatch.setattr(update, "SystemSteps", lambda *a, **k: FakeSteps())
    monkeypatch.setattr(update, "active_drafts", lambda url: 2)
    asked = []
    monkeypatch.setattr("builtins.input", lambda q: asked.append(q) or answer)
    assert update.main(["--base", str(base), "--rollback"]) == code
    out = capsys.readouterr().out
    assert "2 份草稿" in out
    assert len(asked) == 1


def test_update_with_yes_still_prints_active_drafts_warning(tmp_path, base, capsys, monkeypatch):
    install(tmp_path, base, "1.0.0")
    bundle = make_bundle(tmp_path, "1.1.0")
    monkeypatch.setattr(update, "SystemSteps", lambda *a, **k: FakeSteps())
    monkeypatch.setattr(update, "active_drafts", lambda url: 3)
    assert update.main(["--base", str(base), "--bundle", str(bundle), "--yes"]) == 0
    out = capsys.readouterr().out
    assert "3 份草稿" in out
    assert update.read_state(base)["current"] == "1.1.0"


def test_no_warning_without_active_drafts(tmp_path, base, capsys, monkeypatch):
    _installed_two_versions(tmp_path, base)
    monkeypatch.setattr(update, "SystemSteps", lambda *a, **k: FakeSteps())
    monkeypatch.setattr(update, "active_drafts", lambda url: 0)
    assert update.main(["--base", str(base), "--rollback", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "份草稿" not in out and "無法確認" not in out


def test_unknown_drafts_prints_note(tmp_path, base, capsys, monkeypatch):
    _installed_two_versions(tmp_path, base)
    monkeypatch.setattr(update, "SystemSteps", lambda *a, **k: FakeSteps())
    monkeypatch.setattr(update, "active_drafts", lambda url: None)
    assert update.main(["--base", str(base), "--rollback", "--yes"]) == 0
    assert "無法確認" in capsys.readouterr().out


def test_active_drafts_swallows_any_error(monkeypatch):
    import http.client

    def boom(*a, **k):
        raise http.client.IncompleteRead(b"")
    monkeypatch.setattr(update.urllib.request, "urlopen", boom)
    assert update.active_drafts("http://127.0.0.1:8000/health/drafts") is None


def test_drafts_rechecked_right_before_restart(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps()
    logs = []
    checks = []

    def warning():
        checks.append([c[0] for c in steps.calls])
        return "⚠️ 目前有 1 份草稿"

    updater = update.Updater(base, steps, log=logs.append, drafts_warning=warning)
    updater.install(make_bundle(tmp_path, "1.1.0"))
    assert checks == [["prepare", "self_test"]]          # 安裝與自我測試之後、重啟之前
    assert "⚠️ 目前有 1 份草稿" in logs


def test_active_drafts_counts_unfetched(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return b'{"queued": 1, "running": 1, "unfetched": 2}'

    monkeypatch.setattr(update.urllib.request, "urlopen", lambda *a, **k: Resp())
    assert update.active_drafts("http://127.0.0.1:8000/health/drafts") == 4


def test_declining_restart_cancels_update_before_switch(tmp_path, base):
    install(tmp_path, base, "1.0.0")
    steps = FakeSteps()
    updater = update.Updater(base, steps, drafts_warning=lambda: "⚠️ 目前有 1 份草稿",
                             confirm_restart=lambda w: False)
    with pytest.raises(update.UpdateError, match="已取消更新"):
        updater.install(make_bundle(tmp_path, "1.1.0"))
    assert update.read_state(base)["current"] == "1.0.0"
    assert not (base / "releases" / "1.1.0").exists()
    assert ("restart",) not in steps.calls


def test_drafts_check_error_does_not_break_update(tmp_path, base):
    install(tmp_path, base, "1.0.0")

    def boom():
        raise RuntimeError("x")
    updater = update.Updater(base, FakeSteps(), drafts_warning=boom)
    updater.install(make_bundle(tmp_path, "1.1.0"))
    assert update.read_state(base)["current"] == "1.1.0"


def test_self_test_ignores_allowed_clients(tmp_path, monkeypatch):
    """env.sh 的 ALLOWED_CLIENTS 不可傳給自我測試，否則測試的請求被拒絕、無法更新。"""
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["env"] = kwargs.get("env")
        return type("R", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setenv("ALLOWED_CLIENTS", "10.0.5.0/24")
    monkeypatch.setattr(update.subprocess, "run", fake_run)
    update.SystemSteps(sys.executable, "http://127.0.0.1:8000/health").self_test(tmp_path)
    assert seen["env"] is not None and "ALLOWED_CLIENTS" not in seen["env"]
