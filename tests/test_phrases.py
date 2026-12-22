"""#11（tasks 第 10 項）常見句型：用設定檔的 phrases 產生穩定 GGO、術後變化等固定句子。

原則：句型只在「該肺葉的每個關鍵字都由句型涵蓋」時使用；涵蓋不了的整段留給 LLM（#12），不丟掉醫師的資訊。
"""

from pathlib import Path

import pytest
import yaml

from app.keywords import parse_keywords
from app.phrases import PHRASE_EXAMPLES, apply_phrases

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples" / "free_text"


def _phrase(fmt: str, key: str) -> str:
    return yaml.safe_load((ROOT / "config" / "formats" / f"{fmt}.yaml").read_text(encoding="utf-8"))["phrases"][key]


def _flat(text: str) -> str:
    return " ".join(text.split())


def phrases(text: str):
    parsed = parse_keywords(text)
    assert parsed.errors == (), parsed.errors
    return apply_phrases(parsed)


# ---------- C：穩定 GGO ----------

def test_stable_ggo_matches_report_18():
    r = phrases("格式: C\nCMP: 2023/12/18\nRUL: GGO 4 mm, stable\n")
    assert r.unmatched == ()
    (m,) = r.matched
    assert m.finding == 0
    assert m.title == "Right Upper Lobe"
    assert m.text == _phrase("C", "stable_ggo").format(size_mm="4", lobe_abbr="RUL", cmp_date="2023/12/18")
    sample = (SAMPLES / "report_18.txt").read_text(encoding="utf-8")
    assert _flat(m.text) in _flat(sample)
    assert m.impression == "Stable GGO measuring 4 mm in the RUL with no change since the previous CT scan in 2023/12/18."
    assert _flat(m.impression) in _flat(sample)


def test_stable_ggo_keeps_size_as_written():
    r = phrases("格式: C\nCMP: 2023/08/21\nLLL: 6.0mm GGO, stable\n")
    assert "measuring 6.0 mm is noted in the LLL" in r.matched[0].text
    assert r.matched[0].title == "Left Lower Lobe"


@pytest.mark.parametrize("line", [
    "RUL: GGO 4 mm",                       # 沒寫 stable
    "RUL: GGO 4 mm, stable, prev 3mm",     # 有舊片大小
    "RUL: GGO 0.4 cm, stable",             # 單位是 cm，不換算
    "RUL: part solid GGO 4 mm, stable",    # 多了 part solid
    "RUL: GGO 4 mm, stable, new",          # 多了其他關鍵字
    "RUL/LUL: GGO 4 mm, stable",           # 多個肺葉
    "RUL: GGO 4 mm 5 mm, stable",          # 兩個大小
])
def test_stable_ggo_not_used_when_keywords_not_covered(line):
    r = phrases(f"格式: C\nCMP: 2023/12/18\n{line}\n")
    assert r.matched == () and r.unmatched == (0,)


def test_stable_ggo_needs_cmp_date():
    r = phrases("格式: C\nRUL: GGO 4 mm, stable\n")
    assert r.matched == () and r.unmatched == (0,)


def test_stable_ggo_only_in_format_c():
    r = phrases("格式: E\nCMP: 2023/12/18\nRUL: GGO 4 mm, stable\n")
    assert r.matched == () and r.unmatched == (0,)


# ---------- A：術後變化 ----------

def test_post_op_matches_spec_example_and_report_01():
    r = phrases("格式: A\nCMP: 2023/12/18\nRUL: post-op thickening + stitches, stable\n")
    (m,) = r.matched
    assert m.title == "Right Upper Lobe"
    assert m.text == _phrase("A", "post_op_change").format(lobe="right upper lobe")
    assert m.impression == _phrase("A", "post_op_impression").format(lobe="right upper lobe", cmp_date="2023/12/18")
    sample = _flat((SAMPLES / "report_01.txt").read_text(encoding="utf-8"))
    assert _flat(m.text) in sample


@pytest.mark.parametrize("items", [
    "post-op thickening + stitches, stable",
    "postop thickening and stitches, stable",
    "post-op thickening, stitches, stable",
    "Post-op interlobular thickening with surgical stitches, Stable",
])
def test_post_op_wording_variants(items):
    r = phrases(f"格式: A\nCMP: 2023/12/18\nLLL: {items}\n")
    assert len(r.matched) == 1 and r.matched[0].title == "Left Lower Lobe"


@pytest.mark.parametrize("items", [
    "post-op thickening + stitches",                       # 沒寫 stable
    "post-op thickening, stable",                          # 沒有 stitches
    "stitches, stable",                                    # 沒有術後增厚
    "post-op thickening + stitches, stable, GGO 5mm",      # 多了其他發現
    "post-op thickening + stitches 5mm, stable",           # 有大小
])
def test_post_op_not_used_when_keywords_not_covered(items):
    r = phrases(f"格式: A\nCMP: 2023/12/18\nRUL: {items}\n")
    assert r.matched == () and r.unmatched == (0,)


def test_post_op_multiple_lobes_left_to_llm():
    r = phrases("格式: A\nCMP: 2024/01/01\nRUL/LUL: post-op thickening + stitches, stable\n")
    assert r.unmatched == (0,)


def test_lingula_title():
    r = phrases("格式: A\nCMP: 2023/12/18\nLingula: post-op thickening + stitches, stable\n")
    assert r.matched[0].title == "Left Lingular Segment"
    assert "over the left lingular segment." in r.matched[0].text


# ---------- 多個肺葉：有的套句型、有的留給 LLM ----------

def test_mixed_findings_keep_order_and_indices():
    r = phrases("格式: A\nCMP: 2023/12/18\nRUL: post-op thickening + stitches, stable\n"
                "LLL: part solid nodule 16.3mm, prev 35mm, response\n")
    assert [m.finding for m in r.matched] == [0]
    assert r.unmatched == (1,)


# ---------- D：12 個月追蹤 ----------

@pytest.mark.parametrize("rec", ["follow up 12m", "f/u 12 months", "Follow-up in 12 months"])
def test_small_nodule_followup(rec):
    r = phrases(f"格式: D\nRML: dense nodule 3.5mm\nrec: {rec}\n")
    assert r.impression_tail == _phrase("D", "small_nodule_followup")
    assert r.rec_used


@pytest.mark.parametrize("text", [
    "格式: D\nrec: follow up 6m\n",
    "格式: D\nrec: follow up 12m, biopsy\n",
    "格式: A\nrec: follow up 12m\n",
    "格式: D\n",
    "格式: D\nother: atherosclerotic changes in coronary artery\nrec: follow up 12m\n",   # 沒有病灶
])
def test_small_nodule_followup_not_used(text):
    r = phrases(text)
    assert r.impression_tail is None and not r.rec_used


def test_parsed_with_errors_is_rejected():
    parsed = parse_keywords("格式: X\n")
    with pytest.raises(ValueError):
        apply_phrases(parsed)


# ---------- 畫面上的常見句型寫法（/api/report/options） ----------

@pytest.mark.parametrize("fmt, example", [(f, e) for f, es in PHRASE_EXAMPLES.items() for e in es])
def test_phrase_examples_really_trigger_phrases(fmt, example):
    """畫面告訴醫師「這樣寫會套用常見句型」，就必須真的套用。"""
    keywords = f"格式: {fmt}\nCMP: 2023/12/18\n{example}\n"
    if fmt == "D":
        keywords += "RML: dense nodule 3.5mm\n"   # D 的追蹤句要有肺葉病灶
    parsed = parse_keywords(keywords)
    assert parsed.errors == ()
    result = apply_phrases(parsed)
    assert result.matched or result.impression_tail
