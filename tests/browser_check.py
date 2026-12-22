"""瀏覽器實測（手動執行，CI 不跑）：勾選 → 預覽 → 複製 → 讀回剪貼簿比對 CRLF，並測修訂分期。

以本機的非 127.0.0.1 位址開啟（非安全環境，走 execCommand 備用方案），模擬醫師電腦以 http://<IP> 開啟；
另以 localhost（安全環境）測 navigator.clipboard。需要 Linux（hostname -I）與 Playwright，在 Dev Container 執行：

    pip install playwright && python -m playwright install --with-deps chromium
    python tests/browser_check.py            # 設定 BROWSER_CHECK_OUT=<資料夾> 才存截圖（不要存在 repo 內）

真正的驗收仍要從另一台電腦開啟並貼到報告系統（docs/deploy.md「前端驗收」）。
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

OUT = os.environ.get("BROWSER_CHECK_OUT")  # 截圖含草稿內容：只在指定時存，且不要存在 repo 內
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with socket.socket() as s:  # 用沒被占用的連接埠，避免測到別的伺服器
    s.bind(("", 0))
    PORT = s.getsockname()[1]
ip = subprocess.check_output(["hostname", "-I"], text=True).split()[0]
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(PORT)],
                          cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(50):
    if server.poll() is not None:
        sys.exit("伺服器無法啟動")
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health")
        break
    except Exception:
        time.sleep(0.2)
else:
    server.terminate()
    sys.exit("伺服器沒有回應 /health")

FORM = {"imaging_date": "2026/09/30", "modality": ["CT"], "location": ["RLL"], "size": "measurable",
        "size_cm": "5.1", "t": ["T4_nodule"], "n": ["N2b"], "m": ["M1c1"]}
req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/lung-form", data=json.dumps(FORM).encode(),
                             headers={"Content-Type": "application/json"})
expected = json.load(urllib.request.urlopen(req))["text"]
results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)


def wait_preview(page, contains):
    page.wait_for_function("s => document.getElementById('preview').textContent.includes(s)", arg=contains,
                           timeout=5000)


try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
        ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://localhost:{PORT}")
        page = ctx.new_page()
        page.goto(f"http://{ip}:{PORT}/")
        page.click("#app-lung")  # 預設分頁是自由文字報告
        check(f"http://{ip} 不是安全環境（navigator.clipboard 不可用）", page.evaluate("!window.isSecureContext"))
        page.wait_for_selector('input[name="t"][value="T4_nodule"]')
        check("版本號顯示", page.text_content("#version") != "—")

        page.fill("#imaging-date", "2026/09/30")
        for field, value in [("modality", "CT"), ("location", "RLL"), ("t", "T4_nodule"), ("n", "N2b"), ("m", "M1c")]:
            page.check(f'input[name="{field}"][value="{value}"]')
        page.fill("#size-cm", "5.1")
        page.wait_for_function("document.getElementById('errors').textContent.includes('M1c 需細分')", timeout=5000)
        check("M1c 未細分顯示錯誤、不能複製", page.is_disabled("#copy"))
        check("輸入大小自動勾 Measurable", page.is_checked('input[name="size"][value="measurable"]'))
        check("依大小建議 T3", "依大小建議：T3" in page.text_content("#suggested-t"))

        page.uncheck('input[name="m"][value="M1c"]')
        page.check('input[name="m"][value="M1c1"]')
        wait_preview(page, "stage IVB")
        check("預覽與 API 輸出相同", page.text_content("#preview") == expected)
        check("字數顯示", page.text_content("#chars") == f"字數 {len(expected.replace(chr(13) + chr(10), chr(10)))} / 4000")
        if OUT:
            page.screenshot(path=os.path.join(OUT, "form.png"), full_page=True)

        page.click("#copy")
        page.wait_for_function("document.getElementById('copy-status').textContent === '已複製'", timeout=3000)
        reader = ctx.new_page()
        reader.goto(f"http://localhost:{PORT}/health")
        clip = reader.evaluate("navigator.clipboard.readText()")
        check("非 HTTPS 複製：剪貼簿內容與輸出逐字相同（含 CRLF）", clip == expected)
        check("非 HTTPS 複製：剪貼簿有 CRLF", "\r\n" in clip)

        # localhost 是安全環境：走 navigator.clipboard
        reader.evaluate("navigator.clipboard.writeText('')")
        secure = ctx.new_page()
        secure.goto(f"http://localhost:{PORT}/")
        secure.click("#app-lung")
        secure.wait_for_selector('input[name="t"][value="T1a"]')
        secure.fill("#imaging-date", "2026/09/30")
        for field, value in [("modality", "CT"), ("location", "RLL"), ("t", "T4_nodule"), ("n", "N2b"), ("m", "M1c1")]:
            secure.check(f'input[name="{field}"][value="{value}"]')
        secure.fill("#size-cm", "5.1")
        wait_preview(secure, "stage IVB")
        secure.bring_to_front()  # 剪貼簿 API 需要分頁在前景（醫師按按鈕時必然如此）
        secure.click("#copy")  # 焦點還在大小欄位：點擊造成的失焦不可讓複製失效
        secure.wait_for_function("document.getElementById('copy-status').textContent === '已複製'", timeout=3000)
        check("HTTPS／localhost 複製：剪貼簿與輸出逐字相同（含 CRLF）",
              reader.evaluate("navigator.clipboard.readText()") == expected)

        # 改勾選後、新結果回來前不能複製
        page.uncheck('input[name="n"][value="N2b"]')
        check("改勾選後立即停用複製", page.is_disabled("#copy"))
        page.check('input[name="n"][value="N2b"]')
        wait_preview(page, "stage IVB")
        # 清空大小時取消 Measurable
        page.fill("#size-cm", "")
        check("清空大小取消 Measurable", page.is_checked('input[name="size"][value=""]'))
        page.fill("#size-cm", "5.1")
        wait_preview(page, "stage IVB")

        page.bring_to_front()
        # 大小不符提醒
        page.uncheck('input[name="t"][value="T4_nodule"]')
        page.check('input[name="t"][value="T1c"]')
        page.wait_for_function("document.getElementById('warnings').textContent.includes('T 類別與大小不符')", timeout=5000)
        check("大小不符只提醒，仍可複製", not page.is_disabled("#copy"))

        # 修訂分期
        sample = open(os.path.join(ROOT, "data/samples/lung_form/example_revised_staging.txt"), encoding="utf-8").read()
        original = sample[sample.index("Imaging Report Form for the Lung Cancer 肺癌\n"):]
        page.uncheck('input[name="t"][value="T1c"]')
        page.click("#mode-revise")
        page.wait_for_function("document.getElementById('errors').textContent.includes('請先貼上原勾選表')", timeout=5000)
        page.fill("#original", original)
        page.click("#load-original")
        page.wait_for_function("document.getElementById('size-cm').value === '6.7'", timeout=5000)
        check("讀入原勾選表後帶入勾選", page.is_checked('input[name="t"][value="T3_size"]')
              and page.is_checked('input[name="m"][value="M1a"]') and page.is_checked('input[name="location"][value="LUL"]'))
        page.fill("#conf-date", "2026/11/12")
        page.uncheck('input[name="t"][value="T3_size"]')
        page.check('input[name="t"][value="T4_size"]')
        page.uncheck('input[name="n"][value="N3"]')
        page.check('input[name="n"][value="N2a"]')
        page.uncheck('input[name="m"][value="M1a"]')
        page.check('input[name="m"][value="M0"]')
        page.fill("#size-cm", "7.5")
        wait_preview(page, "revised staging after 11/12")
        text = page.text_content("#preview")
        check("修訂版在上、原版在下", text.index("revised staging after 11/12") < text.index("T3N3M1a"))
        check("修訂版 IMP 重新產生", "T4N2aM0, stage IIIB" in text)
        check("超過 4000 字提醒", "超過 4000 字" in page.text_content("#warnings"))
        if OUT:
            page.screenshot(path=os.path.join(OUT, "revise.png"), full_page=True)

        page.fill("#original", original + " ")
        page.wait_for_function("document.getElementById('errors').textContent.includes('請先貼上原勾選表')", timeout=5000)
        check("改了貼上內容後要重新讀入", page.is_disabled("#copy"))
        page.fill("#original", "garbage")
        page.click("#load-original")
        page.wait_for_function("document.getElementById('errors').textContent.includes('原勾選表：找不到勾選表')", timeout=5000)
        check("貼錯內容顯示錯誤", page.is_disabled("#copy"))
        browser.close()

finally:
    server.terminate()
    server.wait()
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
