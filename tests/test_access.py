"""允許連線的 IP 清單（環境變數 ALLOWED_CLIENTS）：只讓醫師電腦連線，Mac 本機一律允許。"""

import logging

import pytest
from fastapi.testclient import TestClient

from app.access import parse_allowed
from app.main import app

DOCTOR = "10.0.0.23"
OTHER = "10.0.9.9"


def get(host: str, path: str = "/"):
    return TestClient(app, client=(host, 50000)).get(path)


@pytest.fixture
def allow(monkeypatch):
    def set_value(value: str | None):
        if value is None:
            monkeypatch.delenv("ALLOWED_CLIENTS", raising=False)
        else:
            monkeypatch.setenv("ALLOWED_CLIENTS", value)
    return set_value


# ---------- 解析 ----------

@pytest.mark.parametrize("value, n", [
    ("10.0.0.23", 1),
    ("10.0.0.23, 10.0.5.0/24", 2),
    (" 10.0.0.23 ,10.0.0.24 ", 2),
    ("fd00::1, fd00:1::/64", 2),
])
def test_parse(value, n):
    assert len(parse_allowed(value)) == n


@pytest.mark.parametrize("value", [None, "", "   "])
def test_blank_means_not_set(value):
    assert parse_allowed(value) is None


@pytest.mark.parametrize("value", ["10.0.0.256", "doctor-pc", "10.0.0.0/33", "10.0.0.23,,", "10.0.0.1/24x"])
def test_invalid_value_raises(value):
    with pytest.raises(ValueError):
        parse_allowed(value)


def test_network_with_host_bits_is_accepted():
    """10.0.5.7/24 這種寫法視為整個 10.0.5.0/24，不必要求管理者寫網段起點。"""
    (net,) = parse_allowed("10.0.5.7/24")
    assert str(net) == "10.0.5.0/24"


# ---------- 連線 ----------

def test_not_set_allows_everyone(allow):
    allow(None)
    assert get(OTHER).status_code == 200


@pytest.mark.parametrize("path", ["/", "/health", "/api/report/options", "/static/app.js"])
def test_listed_ip_is_allowed(allow, path):
    allow(DOCTOR)
    assert get(DOCTOR, path).status_code == 200


@pytest.mark.parametrize("path", ["/", "/health", "/api/report/options", "/static/app.js", "/no-such-path"])
def test_other_ip_is_rejected_everywhere(allow, path):
    allow(DOCTOR)
    assert get(OTHER, path).status_code == 403


def test_network_range(allow):
    allow("10.0.5.0/24")
    assert get("10.0.5.200").status_code == 200
    assert get("10.0.6.1").status_code == 403


def test_ipv4_mapped_ipv6_client(allow):
    allow(DOCTOR)
    assert get(f"::ffff:{DOCTOR}").status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_loopback_always_allowed(allow, host):
    """更新程式從 Mac 本機做健康檢查，不在清單也要能連。"""
    allow(DOCTOR)
    assert get(host, "/health").status_code == 200


def test_invalid_setting_rejects_remote_but_not_loopback(allow, caplog):
    """設定寫錯時不可變成全部開放：拒絕外部連線、本機照常，log 寫明是設定錯誤（不寫設定值）。"""
    allow("10.0.0.256")
    with caplog.at_level(logging.ERROR):
        assert get(DOCTOR).status_code == 403
        assert get("127.0.0.1", "/health").status_code == 200
    assert any("ALLOWED_CLIENTS" in r.getMessage() for r in caplog.records)
    assert not any("10.0.0.256" in r.getMessage() for r in caplog.records)


# ---------- 回應與 log ----------

def test_rejected_page_tells_doctor_their_ip(allow):
    allow(DOCTOR)
    r = get(OTHER)
    assert "沒有使用權限" in r.text and OTHER in r.text
    assert r.headers["content-type"].startswith("text/html")
    assert "no-store" in r.headers.get("cache-control", "")


def test_rejected_api_returns_json_error(allow):
    allow(DOCTOR)
    r = TestClient(app, client=(OTHER, 50000)).post("/api/report/compose", json={"keywords": "SENTINEL_1234"})
    assert r.status_code == 403
    assert "沒有使用權限" in r.json()["errors"][0]
    assert "SENTINEL_1234" not in r.text


def test_rejection_is_logged_without_ip(allow, caplog):
    """spec「Log」可記錄的項目沒有 IP：只記被拒絕，不記是哪一台。"""
    allow(DOCTOR)
    with caplog.at_level(logging.INFO):
        get(OTHER)
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "拒絕" in messages
    assert OTHER not in messages
