"""Named research locations. Airport coordinates follow the documented FMZ specification."""

from dataclasses import asdict, dataclass
from datetime import date


@dataclass(frozen=True)
class Airport:
    icao: str
    name: str
    latitude: float
    longitude: float
    timezone: str

    def metadata(self) -> dict:
        return asdict(self)


PUDONG = Airport("ZSPD", "上海浦东国际机场", 31.1443, 121.8083, "Asia/Shanghai")


@dataclass(frozen=True)
class SamplingPoint:
    id: str
    name: str
    latitude: float
    longitude: float


PUDONG_CENTER = SamplingPoint("center", "机场中心参考点", PUDONG.latitude, PUDONG.longitude)
PUDONG_SAMPLING_POINTS = (PUDONG_CENTER,)

# Market slugs and coordinates of their designated observation sites.
CITIES = {
    "shanghai": ("上海", PUDONG),
    "beijing": ("北京", Airport("ZBAA", "北京首都国际机场", 40.0801, 116.5846, "Asia/Shanghai")),
    "guangzhou": ("广州", Airport("ZGGG", "广州白云国际机场", 23.3924, 113.2988, "Asia/Shanghai")),
    "shenzhen": ("深圳", Airport("ZGSZ", "深圳宝安国际机场", 22.6393, 113.8107, "Asia/Shanghai")),
    "wuhan": ("武汉", Airport("ZHHH", "武汉天河国际机场", 30.7838, 114.2081, "Asia/Shanghai")),
    "chengdu": ("成都", Airport("ZUUU", "成都双流国际机场", 30.5785, 103.9471, "Asia/Shanghai")),
    "chongqing": ("重庆", Airport("ZUCK", "重庆江北国际机场", 29.7196, 106.6416, "Asia/Shanghai")),
    "qingdao": ("青岛", Airport("ZSQD", "青岛胶东国际机场", 36.3620, 120.0882, "Asia/Shanghai")),
    "hong-kong": ("香港", Airport("HKO", "香港天文台总部", 22.3019, 114.1742, "Asia/Hong_Kong")),
    "taipei": ("台北", Airport("RCSS", "台北松山机场", 25.0694, 121.5525, "Asia/Taipei")),
}
BY_STATION = {site.icao: (key, name, site) for key, (name, site) in CITIES.items()}
MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)


def market_slug(city, target_date):
    day = date.fromisoformat(target_date)
    return f"highest-temperature-in-{city}-on-{MONTHS[day.month - 1]}-{day.day}-{day.year}"
