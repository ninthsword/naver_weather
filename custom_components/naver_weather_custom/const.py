"""Const for Naver Weather."""
from enum import StrEnum

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    PERCENTAGE,
    Platform,
    UnitOfDensity,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfVolumetricFlux,
)

DOMAIN = "naver_weather_custom"
BRAND = "Naver Weather Custom"
MODEL = "NWeather"
PLATFORMS: list[Platform] = [Platform.WEATHER, Platform.SENSOR]

SW_VERSION = "2.5.3.21"
BSE_URL = "https://search.naver.com/search.naver?query={}"

# area
CONF_AREA  = "area"
CONF_BROWSER_URL = "browser_url"
CONF_LOCATION_ENTITY = "location_entity"
CONF_TODAY = "today"
CONF_REGION = "region"
DEFAULT_AREA = "날씨"
ATTR_RETAINED_WEATHER_UPDATED_AT = "retained_weather_updated_at"


class LocationMethod(StrEnum):
    """Strategy that supplied the last good payload's query."""

    FIXED_AREA = "fixed_area"
    COORDINATE_BOUNDARY = "coordinate_boundary"
    SENSOR_ADDRESS = "sensor_address"
    REMEMBERED_ADDRESS = "remembered_address"


CONDITIONS = {
    "wt1": ["sunny", "맑음", "맑음(낮)"],
    "wt2": ["clear-night", "맑음 (밤)", "맑음(밤)"],
    "wt3": ["partlycloudy", "대체로 흐림", "구름조금(낮)"],
    "wt4": ["partlycloudy", "대체로 흐림", "구름조금(밤)"],
    "wt5": ["partlycloudy", "대체로 흐림", "구름많음(낮)"],
    "wt6": ["partlycloudy", "대체로 흐림", "구름많음(밤)"],
    "wt7": ["cloudy", "흐림", "흐림"],
    "wt8": ["rainy", "비", "약한비"],
    "wt9": ["rainy", "비", "비"],
    "wt10": ["pouring", "호우", "강한비"],
    "wt11": ["snowy", "눈", "약한눈"],
    "wt12": ["snowy", "눈", "눈"],
    "wt13": ["snowy", "눈", "강한눈"],
    "wt14": ["snowy", "눈", "진눈깨비"],
    "wt15": ["rainy", "비", "소나기"],
    "wt16": ["snowy-rainy", "진눈개비", "소낙 눈"],
    "wt17": ["fog", "안개", "안개"],
    "wt18": ["lightning", "번개", "번개,뇌우"],
    "wt19": ["snowy", "눈", "우박"],
    "wt20": ["fog", "안개", "황사"],
    "wt21": ["snowy-rainy", "진눈개비", "비 또는 눈"],
    "wt22": ["rainy", "비", "가끔 비"],
    "wt23": ["snowy", "눈", "가끔 눈"],
    "wt24": ["snowy-rainy", "진눈개비", "가끔 비 또는 눈"],
    "wt25": ["partlycloudy", "대체로 흐림", "흐린 후 갬"],
    "wt26": ["partlycloudy", "대체로 흐림", "뇌우 후 갬"],
    "wt27": ["partlycloudy", "대체로 흐림", "비 후 갬"],
    "wt28": ["partlycloudy", "대체로 흐림", "눈 후 갬"],
    "wt29": ["rainy", "비", "흐려져 비"],
    "wt30": ["snowy", "눈", "흐려져 눈"],
    "wt31": ["rainy", "비", "가끔 비(밤)"],
    "wt32": ["snowy", "눈", "가끔 눈(밤)"],
    "wt33": ["snowy-rainy", "진눈개비", "가끔 비 또는 눈(밤)"],
    "wt34": ["partlycloudy", "대체로 흐림", "흐린 후, 갬(밤)"],
    "wt35": ["partlycloudy", "대체로 흐림", "뇌우 후 갬(밤)"],
    "wt36": ["partlycloudy", "대체로 흐림", "비 후 갬(밤)"],
    "wt37": ["partlycloudy", "대체로 흐림", "눈 후 갬(밤)"],
    "wt38": ["rainy", "비", "흐려져 (밤)"],
    "wt39": ["snowy", "눈", "흐려져 눈(밤)"],
    "wt40": ["fog", "안개", "안개(밤)"],
    "wt41": ["fog", "안개", "황사(밤)"],
    "wt42": ["rainy", "비", "소나기(밤)"],
}

# naver provide infomation
LOCATION    = ["LocationInfo", "위치", "", "mdi:map-marker-radius", "", "location_info"]
CONDITION   = ["Condition",    "날씨", "", "", ""]
NOW_CAST    = ["WeatherCast",  "현재날씨정보", "", "mdi:weather-cloudy", "", "weather_cast"]
NOW_WEATHER = ["NowWeather",   "현재날씨",     "", "mdi:weather-cloudy", "", "now_weather"]

NOW_TEMP = ["NowTemp", "현재온도", UnitOfTemperature.CELSIUS, "mdi:thermometer", SensorDeviceClass.TEMPERATURE, "now_temp"]
MIN_TEMP = ["TodayMinTemp", "최저온도", UnitOfTemperature.CELSIUS, "mdi:thermometer-chevron-down", SensorDeviceClass.TEMPERATURE, "today_min_temp"]
MAX_TEMP = ["TodayMaxTemp", "최고온도", UnitOfTemperature.CELSIUS, "mdi:thermometer-chevron-up", SensorDeviceClass.TEMPERATURE, "today_max_temp"]
FEEL_TEMP = ["TodayFeelTemp", "체감온도", UnitOfTemperature.CELSIUS, "mdi:thermometer", SensorDeviceClass.TEMPERATURE, "today_feel_temp"]

NOW_HUMI = ["Humidity", "현재습도", PERCENTAGE, "mdi:water-percent", SensorDeviceClass.HUMIDITY, "humidity"]

WIND_SPEED = ["WindSpeed",   "현재풍속", UnitOfSpeed.METERS_PER_SECOND, "mdi:weather-windy", SensorDeviceClass.WIND_SPEED, "wind_speed"]
WIND_DIR   = ["WindBearing", "현재풍향", "", "mdi:windsock", "", "wind_bearing"]

RAINFALL = ["Rainfall", "시간당강수량", UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR, "mdi:weather-pouring", SensorDeviceClass.PRECIPITATION_INTENSITY, "rainfall"]

UV = ["TodayUV", "자외선지수", "", "mdi:weather-sunny-alert", ""]
UV_GRADE = ["TodayUVGrade", "자외선등급", "", "mdi:weather-sunny-alert", "", "today_uv_grade"]

UDUST = ["UltraFineDust", "초미세먼지", UnitOfDensity.MICROGRAMS_PER_CUBIC_METER, "mdi:blur-linear",SensorDeviceClass.PM25, "ultra_fine_dust"]
NDUST = ["FineDust", "미세먼지", UnitOfDensity.MICROGRAMS_PER_CUBIC_METER, "mdi:blur", SensorDeviceClass.PM10, "fine_dust"]
UDUST_GRADE = ["UltraFineDustGrade", "초미세먼지등급", "", "mdi:blur-linear", "", "ultra_fine_dust_grade"]
NDUST_GRADE = ["FineDustGrade", "미세먼지등급", "", "mdi:blur", "", "fine_dust_grade"]

OZON_GRADE = ["OzonGrade", "오존", "", "mdi:alpha-o-circle", "", "ozon_grade"]
CO_GRADE  = ["coGrade", "일산화탄소", "", "mdi:molecule-co", "", "co_grade"]
SO2_GRADE = ["so2Grade", "아황산가스", "", "mdi:alpha-s-circle", "", "so2_grade"]
NO2_GRADE = ["no2Grade", "이산화질소", "", "mdi:alpha-n-circle", "", "no2_grade"]
CAI_GRADE = ["caiGrade", "통합대기", "", "mdi:alpha-c-circle", "", "cai_grade"]

TOMORROW_AM = ["tomorrowMState", "내일오전날씨", "", "mdi:weather-cloudy", "", "tomorrow_am_state"]
TOMORROW_PM = ["tomorrowAState", "내일오후날씨", "", "mdi:weather-cloudy", "", "tomorrow_pm_state"]
TOMORROW_MAX = ["tomorrowATemp", "내일최고온도", UnitOfTemperature.CELSIUS, "mdi:thermometer-chevron-up", SensorDeviceClass.TEMPERATURE, "tomorrow_max_temp"]
TOMORROW_MIN = ["tomorrowMTemp", "내일최저온도", UnitOfTemperature.CELSIUS, "mdi:thermometer-chevron-down", SensorDeviceClass.TEMPERATURE, "tomorrow_min_temp"]

RAINY_START     = ["rainyStart",    "비시작시간오늘", "", "mdi:weather-rainy", "", "rainy_start"]
RAINY_START_TMR = ["rainyStartTmr", "비시작시간오늘내일", "", "mdi:weather-rainy", "", "rainy_start_tmr"]

RAIN_PERCENT = ["rainPercent", "강수확률", PERCENTAGE, "mdi:weather-rainy", "", "rain_percent"]

PUBLIC_TIME_C = ["publicTimeC", "현재 및 1시간예보 발표시간", "", "mdi:clock-outline", SensorDeviceClass.TIMESTAMP, "public_time_c"]
PUBLIC_TIME_H = ["publicTimeH", "시간별예보 발표시간", "", "mdi:clock-outline", SensorDeviceClass.TIMESTAMP, "public_time_h"]
PUBLIC_TIME_W = ["publicTimeW", "주간예보 발표시간", "", "mdi:clock-outline", SensorDeviceClass.TIMESTAMP, "public_time_w"]

WEATHER_INFO = {
    LOCATION[0]: LOCATION,
    NOW_CAST[0]: NOW_CAST,
    NOW_TEMP[0]: NOW_TEMP,
    MIN_TEMP[0]: MIN_TEMP,
    MAX_TEMP[0]: MAX_TEMP,
    FEEL_TEMP[0]: FEEL_TEMP,
    NOW_HUMI[0]: NOW_HUMI,
    WIND_SPEED[0]: WIND_SPEED,
    WIND_DIR[0]: WIND_DIR,
    RAINFALL[0]: RAINFALL,
#    UV[0]: UV,
    UV_GRADE[0]: UV_GRADE,
    UDUST[0]: UDUST,
    NDUST[0]: NDUST,
    UDUST_GRADE[0]: UDUST_GRADE,
    NDUST_GRADE[0]: NDUST_GRADE,
    OZON_GRADE[0]: OZON_GRADE,
    CO_GRADE[0]: CO_GRADE,
    SO2_GRADE[0]: SO2_GRADE,
    NO2_GRADE[0]: NO2_GRADE,
    CAI_GRADE[0]: CAI_GRADE,
    TOMORROW_PM[0]: TOMORROW_PM,
    TOMORROW_MAX[0]: TOMORROW_MAX,
    TOMORROW_AM[0]: TOMORROW_AM,
    TOMORROW_MIN[0]: TOMORROW_MIN,
    RAINY_START[0]: RAINY_START,
    RAINY_START_TMR[0]: RAINY_START_TMR,
    RAIN_PERCENT[0]: RAIN_PERCENT,
    NOW_WEATHER[0]: NOW_WEATHER,
    PUBLIC_TIME_C[0]: PUBLIC_TIME_C,
    PUBLIC_TIME_H[0]: PUBLIC_TIME_H,
    PUBLIC_TIME_W[0]: PUBLIC_TIME_W,
}
