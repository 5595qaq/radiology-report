"""Claude Code 的專案設定（.claude/）：不能有例外的規則由權限設定強制，不只寫在 CLAUDE.md。
這些規則被誤刪時測試失敗（docs/decisions.md 2026/12/23）。"""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / ".claude" / "settings.json"
SKILLS = ROOT / ".claude" / "skills"


def _permissions() -> dict:
    return json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    return yaml.safe_load(text.split("---\n")[1])


def test_raw_patient_data_cannot_be_read_or_edited():
    deny = _permissions()["deny"]
    assert "Read(/data/raw/**)" in deny and "Edit(/data/raw/**)" in deny


def test_doctor_text_samples_and_expected_answers_need_approval():
    ask = _permissions()["ask"]
    for rule in ("Edit(/config/**)", "Edit(/data/**)", "Edit(/tests/staging_cases.csv)", "Edit(/.claude/**)"):
        assert rule in ask, rule


def test_no_broad_allow_rules():
    """專案設定不放 allow（個人的放 settings.local.json），避免替所有人放寬權限。"""
    assert not _permissions().get("allow")


def test_skills_have_name_and_description():
    for name in ("open-pr", "release"):
        meta = _frontmatter(SKILLS / name / "SKILL.md")
        assert meta["name"] == name and meta["description"]


def test_release_only_runs_when_the_user_asks():
    """發版有對外的副作用，只能由人輸入 /release 啟動。"""
    assert _frontmatter(SKILLS / "release" / "SKILL.md")["disable-model-invocation"] is True


def test_claude_md_points_to_the_skills():
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "open-pr" in text and "/release" in text and ".claude/settings.json" in text


def test_rules_are_anchored_at_project_root():
    """code review：./path 依目前目錄，在子資料夾開 Claude 會對不上；/path 固定在專案根目錄。"""
    perms = _permissions()
    assert all(r.split("(", 1)[1].startswith("/") for r in perms["deny"] + perms["ask"])


def test_open_pr_follows_the_pr_template():
    """code review：gh pr create --body-file 不會套用 .github/pull_request_template.md，skill 要照範本寫。"""
    skill = (SKILLS / "open-pr" / "SKILL.md").read_text(encoding="utf-8")
    template = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
    assert "pull_request_template.md" in skill
    for heading in ("## 這個 PR 做了什麼", "## Code review 結果", "## 檢查清單"):
        assert heading in template and heading in skill
