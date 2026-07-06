from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
import json
import os
import random
import time
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "air_quality_hcm_2026")

AQICN_TOKEN = os.environ.get("AQICN_TOKEN", "")
AQICN_PRIMARY_FEED = os.environ.get("AQICN_FEED", "@8767")
AQICN_FALLBACK_FEEDS = [
    feed.strip()
    for feed in os.environ.get("AQICN_FALLBACK_FEEDS", "ho chi minh,hcmc,saigon").split(",")
    if feed.strip()
]
AQICN_REQUIRE_HCM = os.environ.get("AQICN_REQUIRE_HCM", "1") != "0"
AQICN_CACHE_TTL = int(os.environ.get("AQICN_CACHE_TTL", "300"))
_aqicn_cache = {"expires_at": 0, "payload": None}

# ============================================================
# DỮ LIỆU GIẢ LẬP
# ============================================================

# Chỉ số AQI hiện tại
current_aqi_data = {
    "aqi": 78,
    "status": "Trung bình",
    "pm25": 32,
    "pm10": 58,
    "no2": 16,
    "co": 0.6,
    "so2": 8,
    "updated_at": ""
}


def get_current_aqi_snapshot():
    snapshot = current_aqi_data.copy()
    snapshot["updated_at"] = datetime.now().strftime("%d/%m/%Y %H:%M")
    snapshot["station"] = "Dữ liệu mô phỏng"
    snapshot["source"] = "Fallback"
    snapshot["source_detail"] = "Không có dữ liệu AQICN khả dụng"
    snapshot["is_live"] = False
    snapshot["feed"] = ""
    snapshot["dominant"] = "pm25"
    snapshot["data_mode"] = "fallback"
    snapshot["aqi_label"] = "AQI hiện tại"
    return snapshot


def parse_number(value, default=None):
    if value in (None, "", "-"):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if number.is_integer() else round(number, 1)


def display_value(value):
    return "--" if value is None else value


def format_display_datetime(value):
    if not value:
        return datetime.now().strftime("%d/%m/%Y %H:%M")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(value, pattern).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            continue
    return value


def extract_display_time(value):
    formatted = format_display_datetime(value)
    if " " in formatted:
        return formatted.rsplit(" ", 1)[-1][:5]
    return formatted[-5:] if len(formatted) >= 5 else formatted


def get_aqi_status(aqi):
    value = parse_number(aqi)
    if value is None:
        return "Chưa có dữ liệu"
    if value <= 50:
        return "Tốt"
    if value <= 100:
        return "Trung bình"
    if value <= 150:
        return "Kém"
    if value <= 200:
        return "Xấu"
    if value <= 300:
        return "Rất xấu"
    return "Nguy hại"


def get_iaqi_value(iaqi, key):
    item = iaqi.get(key) if isinstance(iaqi, dict) else None
    if isinstance(item, dict):
        return parse_number(item.get("v"))
    return None


def get_forecast_avg(data, pollutant):
    daily = ((data.get("forecast") or {}).get("daily") or {}).get(pollutant) or []
    if not daily:
        return None
    api_day = ((data.get("time") or {}).get("s") or datetime.now().strftime("%Y-%m-%d"))[:10]
    selected = next((item for item in daily if item.get("day") == api_day), None) or daily[0]
    return parse_number(selected.get("avg"))


def is_hcm_station(data):
    city = (data or {}).get("city") or {}
    name = (city.get("name") or "").lower()
    aliases = ("ho chi minh", "hồ chí minh", "saigon", "sài gòn", "tphcm")
    if any(alias in name for alias in aliases):
        return True

    geo = city.get("geo") or []
    if len(geo) >= 2:
        lat = parse_number(geo[0])
        lon = parse_number(geo[1])
        return lat is not None and lon is not None and 10.35 <= lat <= 11.2 and 106.35 <= lon <= 107.05
    return False


def get_hcm_forecast_aqi(data):
    values = [
        value
        for value in (
            get_forecast_avg(data, "pm25"),
            get_forecast_avg(data, "pm10"),
            get_forecast_avg(data, "o3"),
        )
        if value is not None
    ]
    return max(values) if values else None


def fetch_aqicn_feed(feed):
    encoded_feed = quote(feed, safe=":@;,_-")
    url = f"https://api.waqi.info/feed/{encoded_feed}/?token={AQICN_TOKEN}"
    with urlopen(url, timeout=12) as response:
        payload = json.load(response)
    if payload.get("status") != "ok" or not isinstance(payload.get("data"), dict):
        message = payload.get("data") or payload.get("status") or "unknown"
        raise ValueError(f"AQICN returned {message}")
    return payload["data"]


def get_aqicn_data():
    now = time.time()
    cached = _aqicn_cache.get("payload")
    if cached and _aqicn_cache.get("expires_at", 0) > now:
        return cached

    feeds = [AQICN_PRIMARY_FEED, *AQICN_FALLBACK_FEEDS]
    first_valid = None
    errors = []

    for feed in feeds:
        try:
            data = fetch_aqicn_feed(feed)
        except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{feed}: {type(exc).__name__}")
            continue

        if AQICN_REQUIRE_HCM and not is_hcm_station(data):
            station_name = ((data.get("city") or {}).get("name") or "Unknown station")
            errors.append(f"{feed}: skipped non-HCM station ({station_name})")
            continue

        result = {"feed": feed, "data": data, "errors": errors}
        if first_valid is None:
            first_valid = result
        if parse_number(data.get("aqi")) is not None or get_hcm_forecast_aqi(data) is not None:
            _aqicn_cache["payload"] = result
            _aqicn_cache["expires_at"] = now + AQICN_CACHE_TTL
            return result

    if first_valid:
        first_valid["errors"] = errors
        _aqicn_cache["payload"] = first_valid
        _aqicn_cache["expires_at"] = now + AQICN_CACHE_TTL
        return first_valid

    fallback = {"feed": "", "data": None, "errors": errors or ["AQICN unavailable"]}
    _aqicn_cache["payload"] = fallback
    _aqicn_cache["expires_at"] = now + 60
    return fallback


def build_current_from_aqicn(aqicn_result):
    data = aqicn_result.get("data") if aqicn_result else None
    if not data:
        return get_current_aqi_snapshot()

    iaqi = data.get("iaqi") or {}
    city = data.get("city") or {}
    current = get_current_aqi_snapshot()
    aqi = parse_number(data.get("aqi"))

    pm25_value = get_iaqi_value(iaqi, "pm25") or get_forecast_avg(data, "pm25")
    pm10_value = get_iaqi_value(iaqi, "pm10") or get_forecast_avg(data, "pm10")
    o3_value = get_iaqi_value(iaqi, "o3") or get_forecast_avg(data, "o3")

    if aqi is None:
        aqi = get_hcm_forecast_aqi(data)

    if aqi is None:
        current["source_detail"] = "AQICN có phản hồi từ trạm TP.HCM nhưng chưa công bố AQI hiện tại"
        current["station"] = city.get("name") or "Ho Chi Minh City AQICN station"
        current["feed"] = aqicn_result.get("feed", "")
        return current

    is_forecast_mode = parse_number(data.get("aqi")) is None

    current.update({
        "aqi": aqi,
        "status": get_aqi_status(aqi),
        "pm25": display_value(pm25_value),
        "pm10": display_value(pm10_value),
        "no2": display_value(get_iaqi_value(iaqi, "no2")),
        "co": display_value(get_iaqi_value(iaqi, "co")),
        "so2": display_value(get_iaqi_value(iaqi, "so2")),
        "o3": display_value(o3_value),
        "temperature": display_value(get_iaqi_value(iaqi, "t")),
        "humidity": display_value(get_iaqi_value(iaqi, "h")),
        "pressure": display_value(get_iaqi_value(iaqi, "p")),
        "updated_at": format_display_datetime((data.get("time") or {}).get("s")),
        "station": city.get("name") or "AQICN station",
        "source": "AQICN HCM" if is_forecast_mode else "AQICN Live",
        "source_detail": "Trạm TP.HCM chưa công bố AQI realtime, đang hiển thị dự báo AQICN cho TP.HCM" if is_forecast_mode else "Dữ liệu server-side từ World Air Quality Index",
        "is_live": True,
        "feed": aqicn_result.get("feed", ""),
        "dominant": data.get("dominentpol") or ("forecast" if is_forecast_mode else "aqi"),
        "data_mode": "forecast" if is_forecast_mode else "live",
        "aqi_label": "Dự báo AQI TP.HCM" if is_forecast_mode else "AQI hiện tại",
    })
    return current


def make_sensor(id_, name, value, unit, icon, description, accent, trend="Live"):
    numeric = parse_number(value)
    return {
        "id": id_,
        "name": name,
        "value": display_value(numeric),
        "unit": unit if numeric is not None else "",
        "status": get_aqi_status(numeric) if numeric is not None else "Chưa có dữ liệu",
        "status_color": "green" if numeric is not None and numeric <= 50 else "yellow",
        "icon": icon,
        "description": description,
        "trend": trend if numeric is not None else "N/A",
        "accent": accent
    }


def build_sensors(current_aqi):
    if not current_aqi.get("is_live"):
        return sensors

    return [
        make_sensor("pm25", "PM2.5", current_aqi.get("pm25"), "AQI", "cloud-fog", "Chỉ số phụ PM2.5 từ AQICN hoặc dự báo ngày.", "rose"),
        make_sensor("pm10", "PM10", current_aqi.get("pm10"), "AQI", "wind", "Chỉ số phụ PM10 tại trạm AQICN gần nhất.", "amber"),
        make_sensor("o3", "O₃", current_aqi.get("o3"), "AQI", "sun", "Ozone tầng mặt đất khi trạm có công bố.", "sky"),
        make_sensor("no2", "NO₂", current_aqi.get("no2"), "AQI", "car-front", "Nitrogen dioxide liên quan đến giao thông đô thị.", "emerald"),
        make_sensor("so2", "SO₂", current_aqi.get("so2"), "AQI", "factory", "Sulfur dioxide từ nguồn đốt và công nghiệp.", "violet"),
        make_sensor("aqi", "AQI", current_aqi.get("aqi"), "", "activity", "Chỉ số chất lượng không khí tổng hợp từ AQICN.", "orange"),
    ]


def build_chart_data(aqicn_result):
    data = aqicn_result.get("data") if aqicn_result else None
    daily = ((data or {}).get("forecast") or {}).get("daily") or {}
    pm25_daily = daily.get("pm25") or []
    pm10_daily = daily.get("pm10") or []

    if pm25_daily or pm10_daily:
        rows_by_day = {}
        for item in pm25_daily:
            rows_by_day.setdefault(item.get("day"), {})["pm25"] = parse_number(item.get("avg"), 0)
        for item in pm10_daily:
            rows_by_day.setdefault(item.get("day"), {})["pm10"] = parse_number(item.get("avg"), 0)

        rows = [(day, values) for day, values in rows_by_day.items() if day]
        rows.sort(key=lambda pair: pair[0])
        labels = [datetime.strptime(day, "%Y-%m-%d").strftime("%d/%m") for day, _ in rows]
        pm25_values = [values.get("pm25", 0) for _, values in rows]
        pm10_values = [values.get("pm10", 0) for _, values in rows]
        aqi_values = [max(values.get("pm25", 0), values.get("pm10", 0)) for _, values in rows]
        return {
            "labels": labels,
            "pm25": pm25_values,
            "pm10": pm10_values,
            "aqi": aqi_values,
            "source": "aqicn_forecast",
            "source_label": "Dự báo AQICN"
        }

    chart = generate_chart_data()
    chart["source"] = "fallback"
    chart["source_label"] = "Dữ liệu mô phỏng"
    return chart


def build_station_status(current_aqi):
    if not current_aqi.get("is_live"):
        return station_status

    name = current_aqi.get("station") or "AQICN station"
    short_name = name.split(",")[0]
    temperature = current_aqi.get("temperature")
    humidity = current_aqi.get("humidity")
    return [
        {
            "name": short_name,
            "aqi": current_aqi.get("aqi"),
            "status": current_aqi.get("status"),
            "pm25": current_aqi.get("pm25"),
            "signal": current_aqi.get("source")
        },
        {
            "name": "Nhiệt độ",
            "aqi": f"{temperature}°C" if temperature != "--" else "--",
            "status": "Thời tiết",
            "pm25": "--",
            "signal": "AQICN weather"
        },
        {
            "name": "Độ ẩm",
            "aqi": f"{humidity}%" if humidity != "--" else "--",
            "status": "Thời tiết",
            "pm25": "--",
            "signal": "AQICN weather"
        },
        {
            "name": "Áp suất",
            "aqi": current_aqi.get("pressure"),
            "status": "Thời tiết",
            "pm25": "--",
            "signal": "AQICN weather"
        },
    ]


def build_alerts(current_aqi):
    if not current_aqi.get("is_live"):
        return alerts

    aqi = parse_number(current_aqi.get("aqi"))
    if aqi is None:
        return alerts

    if aqi <= 50:
        lead = {"type": "info", "icon": "badge-check", "title": "Không khí đang ở mức tốt", "message": "AQI hiện tại thấp, phù hợp cho phần lớn hoạt động ngoài trời."}
    elif aqi <= 100:
        lead = {"type": "warning", "icon": "triangle-alert", "title": "AQI ở mức trung bình", "message": "Người nhạy cảm nên theo dõi triệu chứng khi vận động lâu ngoài trời."}
    else:
        lead = {"type": "danger", "icon": "shield-alert", "title": "AQI cần chú ý", "message": "Nên giảm hoạt động ngoài trời kéo dài và cân nhắc khẩu trang lọc bụi mịn."}

    return [
        lead,
        {"type": "info", "icon": "radio-tower", "title": "Nguồn dữ liệu AQICN", "message": f"Trạm đang đọc: {current_aqi.get('station')}."},
        {"type": "warning", "icon": "clock-3", "title": "Thời điểm cập nhật", "message": f"Dữ liệu mới nhất: {current_aqi.get('updated_at')}."},
    ]


def build_summary_stats(current_aqi, chart_data):
    if not current_aqi.get("is_live"):
        return summary_stats

    return [
        {"value": "AQICN", "label": "nguồn dữ liệu live", "desc": current_aqi.get("source_detail")},
        {"value": current_aqi.get("aqi"), "label": f"AQI {current_aqi.get('status')}", "desc": f"Chất ô nhiễm chính: {current_aqi.get('dominant')}."},
        {"value": chart_data.get("source_label", "Forecast"), "label": "biểu đồ dự báo", "desc": "PM2.5 và PM10 từ forecast của AQICN."},
        {"value": extract_display_time(current_aqi.get("updated_at", "")) or "Live", "label": "giờ cập nhật", "desc": current_aqi.get("station")},
    ]


def get_air_quality_context():
    aqicn_result = get_aqicn_data()
    current_aqi = build_current_from_aqicn(aqicn_result)
    chart_data = build_chart_data(aqicn_result)
    return {
        "current_aqi": current_aqi,
        "sensors": build_sensors(current_aqi),
        "chart_data": chart_data,
        "alerts": build_alerts(current_aqi),
        "stations": build_station_status(current_aqi),
        "summary_stats": build_summary_stats(current_aqi, chart_data),
        "api_meta": {
            "provider": "World Air Quality Index (AQICN)",
            "feed": current_aqi.get("feed"),
            "station": current_aqi.get("station"),
            "is_live": current_aqi.get("is_live"),
            "errors": aqicn_result.get("errors", []),
        }
    }

# Dữ liệu cảm biến
sensors = [
    {
        "id": "pm25",
        "name": "PM2.5",
        "value": 32,
        "unit": "µg/m³",
        "status": "Trung bình",
        "status_color": "yellow",
        "icon": "cloud-fog",
        "description": "Bụi mịn kích thước ≤ 2.5 micromet",
        "trend": "+6%",
        "accent": "rose"
    },
    {
        "id": "pm10",
        "name": "PM10",
        "value": 58,
        "unit": "µg/m³",
        "status": "Trung bình",
        "status_color": "yellow",
        "icon": "wind",
        "description": "Bụi thô kích thước ≤ 10 micromet",
        "trend": "+3%",
        "accent": "amber"
    },
    {
        "id": "co",
        "name": "CO",
        "value": 0.6,
        "unit": "ppm",
        "status": "Tốt",
        "status_color": "green",
        "icon": "factory",
        "description": "Khí carbon monoxide",
        "trend": "-2%",
        "accent": "emerald"
    },
    {
        "id": "no2",
        "name": "NO₂",
        "value": 16,
        "unit": "ppb",
        "status": "Tốt",
        "status_color": "green",
        "icon": "car-front",
        "description": "Khí nitrogen dioxide",
        "trend": "+1%",
        "accent": "sky"
    },
    {
        "id": "so2",
        "name": "SO₂",
        "value": 8,
        "unit": "ppb",
        "status": "Tốt",
        "status_color": "green",
        "icon": "zap",
        "description": "Khí sulfur dioxide",
        "trend": "-4%",
        "accent": "violet"
    },
    {
        "id": "aqi",
        "name": "AQI",
        "value": 78,
        "unit": "",
        "status": "Trung bình",
        "status_color": "yellow",
        "icon": "activity",
        "description": "Chỉ số chất lượng không khí tổng hợp",
        "trend": "+8%",
        "accent": "orange"
    }
]

# Dữ liệu biểu đồ 24 giờ
def generate_chart_data():
    hours = []
    pm25_data = []
    pm10_data = []
    aqi_data = []
    now = datetime.now()
    for i in range(24):
        h = (now - timedelta(hours=23 - i)).strftime("%H:00")
        hours.append(h)
        pm25_data.append(round(random.uniform(18, 55), 1))
        pm10_data.append(round(random.uniform(35, 80), 1))
        aqi_data.append(round(random.uniform(45, 120), 1))
    return {
        "labels": hours,
        "pm25": pm25_data,
        "pm10": pm10_data,
        "aqi": aqi_data
    }

# Lịch sử dữ liệu
history_data = [
    {"time": "05/07/2026 23:00", "pm25": 32, "pm10": 58, "co": 0.6, "no2": 16, "so2": 8, "aqi": 78, "status": "Trung bình"},
    {"time": "05/07/2026 22:00", "pm25": 28, "pm10": 52, "co": 0.5, "no2": 14, "so2": 7, "aqi": 68, "status": "Trung bình"},
    {"time": "05/07/2026 21:00", "pm25": 45, "pm10": 72, "co": 0.8, "no2": 22, "so2": 12, "aqi": 105, "status": "Xấu"},
    {"time": "05/07/2026 20:00", "pm25": 38, "pm10": 65, "co": 0.7, "no2": 19, "so2": 10, "aqi": 89, "status": "Trung bình"},
    {"time": "05/07/2026 19:00", "pm25": 22, "pm10": 40, "co": 0.4, "no2": 11, "so2": 5, "aqi": 52, "status": "Tốt"},
    {"time": "05/07/2026 18:00", "pm25": 50, "pm10": 78, "co": 0.9, "no2": 25, "so2": 14, "aqi": 118, "status": "Xấu"},
    {"time": "05/07/2026 17:00", "pm25": 18, "pm10": 35, "co": 0.3, "no2": 9, "so2": 4, "aqi": 42, "status": "Tốt"},
]

# Cảnh báo
alerts = [
    {"type": "warning", "icon": "triangle-alert", "title": "PM2.5 vượt ngưỡng khuyến nghị", "message": "Nồng độ PM2.5 hiện tại là 32 µg/m³, cần theo dõi khi hoạt động ngoài trời."},
    {"type": "info", "icon": "info", "title": "AQI ở mức Trung bình", "message": "Chất lượng không khí chấp nhận được nhưng có thể ảnh hưởng đến người nhạy cảm."},
    {"type": "danger", "icon": "shield-alert", "title": "Khuyến nghị sức khỏe", "message": "Người có bệnh hô hấp, tim mạch, trẻ em và người cao tuổi nên giảm vận động mạnh ngoài trời."},
]

# Số liệu tóm tắt cho phần tổng quan
summary_stats = [
    {"value": "24h", "label": "biểu đồ xu hướng", "desc": "Theo dõi biến động PM2.5, PM10 và AQI theo giờ."},
    {"value": "5", "label": "chất ô nhiễm chính", "desc": "Bụi mịn, bụi thô, CO, NO₂ và SO₂."},
    {"value": "3", "label": "mức cảnh báo", "desc": "Thông tin, cảnh báo và khuyến nghị sức khỏe."},
    {"value": "6", "label": "nhóm chỉ số", "desc": "Tổng hợp dữ liệu cảm biến thành AQI dễ hiểu."},
]

# Nguồn gây ô nhiễm không khí đô thị
pollution_sources = [
    {
        "icon": "car-front",
        "title": "Giao thông",
        "desc": "Khí thải từ xe máy, ô tô, xe tải và ùn tắc giờ cao điểm làm tăng NO₂, CO và bụi mịn.",
        "tag": "NO₂ / CO / PM2.5"
    },
    {
        "icon": "hard-hat",
        "title": "Bụi xây dựng",
        "desc": "Thi công, phá dỡ, vận chuyển vật liệu và đường chưa được che chắn làm phát tán PM10.",
        "tag": "PM10"
    },
    {
        "icon": "factory",
        "title": "Công nghiệp",
        "desc": "Hoạt động sản xuất, lò hơi và đốt nhiên liệu hóa thạch có thể phát sinh SO₂, NO₂ và bụi.",
        "tag": "SO₂ / NO₂"
    },
    {
        "icon": "flame",
        "title": "Đốt rác, sinh hoạt",
        "desc": "Đốt rác ngoài trời, bếp than và đốt phụ phẩm làm giảm chất lượng không khí khu dân cư.",
        "tag": "PM2.5 / CO"
    },
]

# Tác động sức khỏe và đời sống
health_impacts = [
    {
        "title": "Đường hô hấp",
        "desc": "Bụi mịn có thể đi sâu vào phổi, làm tăng nguy cơ ho, khó thở, hen suyễn và viêm phế quản.",
        "level": "Nhạy cảm"
    },
    {
        "title": "Tim mạch",
        "desc": "Tiếp xúc kéo dài với không khí ô nhiễm có liên quan đến tăng gánh nặng tim mạch.",
        "level": "Cần lưu ý"
    },
    {
        "title": "Trẻ em & người cao tuổi",
        "desc": "Nhóm có hệ miễn dịch hoặc hô hấp nhạy cảm cần theo dõi AQI trước khi hoạt động ngoài trời.",
        "level": "Ưu tiên bảo vệ"
    },
    {
        "title": "Tầm nhìn & sinh hoạt",
        "desc": "Bụi và sương mù quang hóa làm giảm tầm nhìn, gây khó chịu mắt, mũi và ảnh hưởng sinh hoạt đô thị.",
        "level": "Hằng ngày"
    },
]

# Thang AQI tham khảo
aqi_levels = [
    {"range": "0 - 50", "label": "Tốt", "color": "emerald", "advice": "Không khí sạch, phù hợp cho hầu hết hoạt động ngoài trời."},
    {"range": "51 - 100", "label": "Trung bình", "color": "amber", "advice": "Người nhạy cảm nên giảm thời gian vận động cường độ cao ngoài trời."},
    {"range": "101 - 150", "label": "Kém", "color": "orange", "advice": "Trẻ em, người cao tuổi và người có bệnh nền nên theo dõi triệu chứng."},
    {"range": "151 - 200", "label": "Xấu", "color": "red", "advice": "Hạn chế hoạt động ngoài trời, cân nhắc khẩu trang lọc bụi mịn khi di chuyển."},
]

# Quy trình hệ thống đo
monitoring_steps = [
    {"step": "01", "title": "Thu thập", "desc": "Cảm biến ghi nhận bụi mịn, khí ô nhiễm và điều kiện môi trường theo chu kỳ."},
    {"step": "02", "title": "Phân tích", "desc": "Dữ liệu được chuẩn hóa thành biểu đồ xu hướng, lịch sử đo và chỉ số AQI tổng hợp."},
    {"step": "03", "title": "Cảnh báo", "desc": "Khi chỉ số tăng cao, hệ thống hiển thị khuyến nghị để người dân điều chỉnh hoạt động."},
]

# Trạng thái trạm đo hiển thị trên dashboard
station_status = [
    {"name": "Quận 1", "aqi": 78, "status": "Trung bình", "pm25": 32, "signal": "Ổn định"},
    {"name": "Bình Thạnh", "aqi": 92, "status": "Trung bình", "pm25": 39, "signal": "Tăng nhẹ"},
    {"name": "Thủ Đức", "aqi": 61, "status": "Chấp nhận", "pm25": 24, "signal": "Giảm"},
    {"name": "Tân Bình", "aqi": 105, "status": "Kém", "pm25": 45, "signal": "Cần chú ý"},
]

# Cập nhật dạng Video / Event / Bản tin
update_items = [
    {
        "type": "video",
        "label": "Video",
        "icon": "play-circle",
        "title": "PM2.5 là gì và vì sao mắt thường không nhìn thấy?",
        "summary": "Video ngắn giải thích bụi mịn, đường đi vào cơ thể và cách đọc cảnh báo trong ngày.",
        "meta": "04:28",
        "date": "06/07/2026",
        "image": "https://images.unsplash.com/photo-1534088568595-a066f410bcda?w=900&h=600&fit=crop",
        "featured": True
    },
    {
        "type": "event",
        "label": "Event",
        "icon": "calendar-days",
        "title": "Workshop: Đọc chỉ số AQI trước khi ra ngoài",
        "summary": "Buổi chia sẻ cách đọc PM2.5, PM10, AQI và xây dựng thói quen bảo vệ sức khỏe.",
        "meta": "09:00 • 12/07",
        "date": "12/07/2026",
        "image": "https://images.unsplash.com/photo-1517048676732-d65bc937f952?w=900&h=600&fit=crop",
        "featured": False
    },
    {
        "type": "insight",
        "label": "Bản tin",
        "icon": "newspaper",
        "title": "Bụi tăng cao vào giờ tan tầm: đọc dữ liệu thế nào?",
        "summary": "Phân tích dữ liệu mô phỏng cho thấy PM2.5 tăng rõ ở các khung giờ có mật độ giao thông cao.",
        "meta": "3 phút đọc",
        "date": "06/07/2026",
        "image": "https://images.unsplash.com/photo-1518005020951-eccb494ad742?w=900&h=600&fit=crop",
        "featured": False
    },
    {
        "type": "video",
        "label": "Video",
        "icon": "play-circle",
        "title": "Cách chọn khẩu trang lọc bụi mịn đúng nhu cầu",
        "summary": "Minh họa nhanh các tình huống nên dùng khẩu trang lọc bụi và các sai lầm thường gặp.",
        "meta": "02:45",
        "date": "05/07/2026",
        "image": "https://images.unsplash.com/photo-1584017911766-d451b3d0e843?w=900&h=600&fit=crop",
        "featured": False
    },
    {
        "type": "event",
        "label": "Event",
        "icon": "calendar-days",
        "title": "Community Air Check: đo nhanh quanh trường học",
        "summary": "Hoạt động mô phỏng khảo sát chất lượng không khí tại các tuyến đường đông phương tiện.",
        "meta": "15:30 • 18/07",
        "date": "18/07/2026",
        "image": "https://images.unsplash.com/photo-1494526585095-c41746248156?w=900&h=600&fit=crop",
        "featured": False
    },
    {
        "type": "insight",
        "label": "Bản tin",
        "icon": "bar-chart-3",
        "title": "Ba dấu hiệu cho thấy chất lượng không khí đang xấu đi",
        "summary": "Kết hợp dữ liệu AQI, PM2.5 và cảnh báo sức khỏe để nhận diện rủi ro trong sinh hoạt.",
        "meta": "5 phút đọc",
        "date": "04/07/2026",
        "image": "https://images.unsplash.com/photo-1500530855697-b586d89ba3ee?w=900&h=600&fit=crop",
        "featured": False
    },
]

featured_update = next((item for item in update_items if item["featured"]), update_items[0])

event_schedule = [
    {"date": "12/07", "time": "09:00", "title": "Workshop đọc AQI", "location": "Không gian học tập cộng đồng"},
    {"date": "18/07", "time": "15:30", "title": "Community Air Check", "location": "Khu vực trường học và tuyến đường lớn"},
    {"date": "25/07", "time": "08:00", "title": "Ngày đi lại ít phát thải", "location": "Thử thách trực tuyến"},
]

# Tin tức
news_list = [
    {
        "id": 1,
        "title": "Bản tin mô phỏng: PM2.5 tăng vào khung giờ giao thông cao điểm",
        "summary": "Dữ liệu mẫu cho thấy bụi mịn có xu hướng tăng vào buổi sáng và chiều, khi mật độ phương tiện dày hơn.",
        "image": "https://images.unsplash.com/photo-1516937941344-00b4e0337589?w=600&h=380&fit=crop",
        "date": "06/07/2026",
        "category": "Dữ liệu"
    },
    {
        "id": 2,
        "title": "Cách đọc nhanh AQI trước khi ra ngoài",
        "summary": "AQI giúp chuyển nhiều thông số kỹ thuật thành một mức chất lượng không khí dễ hiểu cho sinh hoạt hằng ngày.",
        "image": "https://images.unsplash.com/photo-1494526585095-c41746248156?w=600&h=380&fit=crop",
        "date": "05/07/2026",
        "category": "Hướng dẫn"
    },
    {
        "id": 3,
        "title": "Giảm phát thải cá nhân từ những lựa chọn nhỏ",
        "summary": "Đi chung xe, dùng phương tiện công cộng, bảo dưỡng xe định kỳ và tiết kiệm điện đều góp phần giảm ô nhiễm.",
        "image": "https://images.unsplash.com/photo-1500530855697-b586d89ba3ee?w=600&h=380&fit=crop",
        "date": "04/07/2026",
        "category": "Hành động"
    }
]

# Giải pháp
solutions = [
    {
        "icon": "bike",
        "title": "Giao thông xanh",
        "tag": "Mobility",
        "impact": "Giảm NO₂ / CO",
        "desc": "Ưu tiên xe buýt điện, metro, làn xe đạp và đi bộ để giảm khí thải giao thông giờ cao điểm.",
        "image": "https://images.unsplash.com/photo-1449965408869-eaa3f722e40d?w=1200&h=900&fit=crop&q=85",
        "credit": "Unsplash"
    },
    {
        "icon": "factory",
        "title": "Kiểm soát khí thải",
        "tag": "Emission",
        "impact": "Giảm SO₂ / PM",
        "desc": "Theo dõi nguồn phát thải công nghiệp, chuẩn hóa kiểm định và cảnh báo khi chỉ số vượt ngưỡng.",
        "image": "https://images.unsplash.com/photo-1518005020951-eccb494ad742?w=1200&h=900&fit=crop&q=85",
        "credit": "Unsplash"
    },
    {
        "icon": "trees",
        "title": "Tăng mảng xanh",
        "tag": "Urban canopy",
        "impact": "Lọc bụi / giảm nhiệt",
        "desc": "Bổ sung cây xanh đường phố, công viên bỏ túi và hành lang xanh quanh khu dân cư đông phương tiện.",
        "image": "https://images.unsplash.com/photo-1441974231531-c6227db76b6e?w=1200&h=900&fit=crop&q=85",
        "credit": "Unsplash"
    },
    {
        "icon": "megaphone",
        "title": "Truyền thông cộng đồng",
        "tag": "Community",
        "impact": "Tăng nhận thức AQI",
        "desc": "Tổ chức workshop đọc AQI, hướng dẫn khẩu trang lọc bụi và bản đồ điểm đo quanh trường học.",
        "image": "https://images.unsplash.com/photo-1517048676732-d65bc937f952?w=1200&h=900&fit=crop&q=85",
        "credit": "Unsplash"
    },
    {
        "icon": "sun",
        "title": "Năng lượng sạch",
        "tag": "Clean power",
        "impact": "Giảm phát thải dài hạn",
        "desc": "Khuyến khích điện mặt trời, tiết kiệm điện và hạ tầng năng lượng tái tạo cho đô thị.",
        "image": "https://images.unsplash.com/photo-1509391366360-2e959784a276?w=1200&h=900&fit=crop&q=85",
        "credit": "Unsplash"
    },
]

# Menu điều hướng
nav_items = [
    {"name": "Dashboard", "href": "#hero"},
    {"name": "Chỉ số", "href": "#metrics"},
    {"name": "Cập nhật", "href": "#updates"},
    {"name": "Video", "href": "#video"},
    {"name": "Event", "href": "#events"},
    {"name": "Giải pháp", "href": "#solutions"},
    {"name": "Liên hệ", "href": "#contact"},
]

# ============================================================
# ROUTES
# ============================================================

@app.route('/')
def index():
    air_quality = get_air_quality_context()
    return render_template('index.html',
                           current_aqi=air_quality["current_aqi"],
                           sensors=air_quality["sensors"],
                           chart_data=air_quality["chart_data"],
                           history=history_data,
                           alerts=air_quality["alerts"],
                           news=news_list,
                           solutions=solutions,
                           nav_items=nav_items,
                           summary_stats=air_quality["summary_stats"],
                           pollution_sources=pollution_sources,
                           health_impacts=health_impacts,
                           aqi_levels=aqi_levels,
                           monitoring_steps=monitoring_steps,
                           stations=air_quality["stations"],
                           updates=update_items,
                           featured_update=featured_update,
                           events=event_schedule,
                           api_meta=air_quality["api_meta"])


@app.route('/api/air-quality')
def api_air_quality():
    air_quality = get_air_quality_context()
    return jsonify({
        "current": air_quality["current_aqi"],
        "sensors": air_quality["sensors"],
        "chart": air_quality["chart_data"],
        "history": history_data,
        "alerts": air_quality["alerts"],
        "aqi_levels": aqi_levels,
        "stations": air_quality["stations"],
        "updates": update_items,
        "events": event_schedule,
        "api_meta": air_quality["api_meta"]
    })


@app.route('/api/news')
def api_news():
    return jsonify({"news": news_list, "updates": update_items, "events": event_schedule})


@app.route('/contact', methods=['POST'])
def contact():
    name = request.form.get('name', '')
    email = request.form.get('email', '')
    message = request.form.get('message', '')
    # Không lưu database – chỉ flash thông báo
    flash(f'Cảm ơn {name}! Nhóm đã nhận được góp ý và sẽ phản hồi qua email {email} sớm nhất.', 'success')
    return redirect(url_for('index') + '#contact')


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
