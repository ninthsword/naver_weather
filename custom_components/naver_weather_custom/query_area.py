"""Select public labels for weather queries and construct their destinations."""

import re
from functools import cache
from ipaddress import IPv4Address, IPv6Address
from itertools import combinations
from unicodedata import normalize
from urllib.parse import quote_plus, unquote, urlsplit

from yarl import URL

from .admin_area import public_admin_labels
from .const import BSE_URL, DEFAULT_AREA

# Short and historical forms of the first tier in the bundled SGIS data.
_PROVINCE_ALIASES = {
    "서울특별시": ("서울", "서울시"),
    "부산광역시": ("부산", "부산시"),
    "대구광역시": ("대구", "대구시"),
    "인천광역시": ("인천", "인천시"),
    "광주광역시": ("광주", "광주시"),
    "대전광역시": ("대전", "대전시"),
    "울산광역시": ("울산", "울산시"),
    "세종특별자치시": ("세종",),
    "경기도": ("경기",),
    "강원특별자치도": ("강원", "강원도"),
    "충청북도": ("충북",),
    "충청남도": ("충남",),
    "전북특별자치도": ("전북", "전라북도"),
    "전라남도": ("전남",),
    "경상북도": ("경북",),
    "경상남도": ("경남",),
    "제주특별자치도": ("제주", "제주도"),
}
# Changwon City Library documents the legal area's spelling and hierarchy.
_CHANGWON_DONG = "경상남도 창원시 성산구 대방동"
_CHANGWON_DONG_QUERY_LABEL = "창원시 대방동"
# Seoul Metropolitan Government's public subway map names Seoul Station.
_FIXED_PLACES = {
    ("서울역",): "서울역",
    ("seoul", "station"): "서울역",
    ("창원시", "대방동"): _CHANGWON_DONG_QUERY_LABEL,
}
_DETAIL_START = re.compile(
    r"(?:[+-]?\d|산\s*\d|\S+(?:대로|로|길|아파트)(?:\s|$)|"
    r"\S+@\S+|(?:전화|연락처|위도|경도|상세주소)\b|[&#?])"
)
# A number before 동 is an apartment building, never a legal dong.
_LEGAL_DONG = re.compile(r"^(?:[가-힣]{1,10}(?:동|읍|면|리)|[가-힣]{1,10}[0-9]{1,2}가)$")
_ORIGIN_AUTHORITY = re.compile(
    r"(?:(?P<literal>\[(?P<ipv6>[0-9a-fA-F:.]+)(?:%25[a-zA-Z0-9_.~-]+)?\])"
    r"|[^:\[\]]+)(?::[0-9]+)?"
)
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII | re.IGNORECASE)


def _words(value: object) -> tuple[str, ...]:
    """Normalize bounded input without inventing a locality from arbitrary text."""
    if not isinstance(value, str) or len(value) > 512:
        return ()
    try:
        text = unquote(normalize("NFKC", value), errors="strict")
    except UnicodeError:
        return ()
    return tuple(normalize("NFKC", text).casefold().replace(",", " ").split())


class AreaCatalog:
    """Match full or abbreviated area paths from trusted public names."""

    def __init__(self, regions: tuple[str, ...]) -> None:
        self.available = bool(regions)
        self._aliases: dict[tuple[str, ...], str | None] = {}
        for region in (*regions, _CHANGWON_DONG) if regions else ():
            path = tuple(region.split())
            if not 2 <= len(path) <= 4:
                continue
            for depth in range(1, len(path) + 1):
                prefix = path[:depth]
                label = " ".join(prefix)
                if label == _CHANGWON_DONG:
                    label = _CHANGWON_DONG_QUERY_LABEL
                # An abbreviated hierarchy can omit some of its parent tiers.
                for size in range(depth):
                    for parents in combinations(prefix[:-1], size):
                        alias = (*parents, prefix[-1])
                        self._add(alias, label)
                        if alias[0] == path[0]:
                            for province in _PROVINCE_ALIASES.get(path[0], ()):
                                self._add((province, *alias[1:]), label)

    def _add(self, alias: tuple[str, ...], label: str) -> None:
        if self._aliases.setdefault(alias, label) != label:
            self._aliases[alias] = None

    def _lookup(self, words: tuple[str, ...], *, exact: bool = False) -> str | None:
        if exact:
            return self._aliases.get(words)
        for length in range(min(4, len(words)), 0, -1):
            key = words[:length]
            if key in self._aliases:
                if length == len(words) or _DETAIL_START.match(" ".join(words[length:])):
                    return self._aliases[key]
                return None
        return None

    def fixed(self, value: object, *, exact: bool = False) -> str | None:
        """Resolve an explicit label, including the default and supported public places."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_AREA
        words = _words(value)
        if words == (DEFAULT_AREA,):
            return DEFAULT_AREA
        if words in _FIXED_PLACES:
            return _FIXED_PLACES[words]
        return self._lookup(words, exact=exact)

    def sensor(self, locality: object, sub_locality: object) -> str | None:
        """Prefer a verified child of the locality and fall back to the verified parent."""
        parent = self._lookup(_words(locality))
        if parent is None:
            return None
        sub = _words(sub_locality)
        child = self._lookup((*parent.split(), *sub))
        if child is None:
            # Some sensors supply the full hierarchy in both fields.
            candidate = self._lookup(sub)
            if candidate and candidate.startswith(parent + " "):
                child = candidate
        return child or parent

    def weather_area(self, query: str, *, fixed: bool) -> str | None:
        """Verify a named weather query just before the integration uses it."""
        value = query.removesuffix(" 날씨")
        if fixed and value.strip():
            return self.fixed(value)
        return self._lookup(_words(value))

    def location_address(
        self, locality: object, sub_locality: object, coordinate_area: str | None
    ) -> str | None:
        """Choose a public address from one current-location reading."""
        parent = self.sensor(locality, None)
        area = self.sensor(locality, sub_locality)
        if area is not None and area != parent:
            return area
        legal_parent = coordinate_area.rpartition(" ")[0] if coordinate_area else parent
        if legal_parent:
            # Send the catalog's own parent label, never alias text.
            legal_parent = self._lookup(tuple(legal_parent.split()), exact=True)
        if legal_parent and isinstance(sub_locality, str):
            name = normalize("NFKC", sub_locality).strip()
            if _LEGAL_DONG.fullmatch(name):
                return f"{legal_parent} {name}"
        return area if area is not None and " " in area else None

    def location_weather_area(self, query: str) -> str | None:
        """Verify a current-location query, including the legal-dong form."""
        value = normalize("NFKC", query).strip().removesuffix(f" {DEFAULT_AREA}")
        parent, _, name = value.rpartition(" ")
        if _LEGAL_DONG.fullmatch(name) and self._lookup(tuple(parent.split(" ")), exact=True) == parent:
            return value
        area = self._lookup(_words(value), exact=True)
        return area if area is not None and " " in area else None

    def air_label(self, query: str, selected: str) -> str | None:
        """Allow only the exact public region or a verified whole-token suffix of it."""
        label, sep, suffix = query.rpartition(" ")
        if not sep or suffix != "미세먼지":
            return None
        if label == selected:
            return selected
        parts = selected.split()
        for start in range(1, len(parts)):
            allowed = " ".join(parts[start:])
            if label == allowed and self._lookup(tuple(parts[start:]), exact=True) == selected:
                return allowed
        return None


class _CatalogUnavailable(Exception):
    """The bundled names could not be read."""


@cache
def _complete_catalog() -> AreaCatalog:
    regions = public_admin_labels()
    if not regions:
        raise _CatalogUnavailable
    return AreaCatalog(regions)


def public_areas() -> AreaCatalog:
    """Cache successful reads only; call in an executor."""
    try:
        return _complete_catalog()
    except _CatalogUnavailable:
        return AreaCatalog(())


def search_query(area: str, kind: str = DEFAULT_AREA) -> str:
    """Add a fixed query keyword to a previously verified label."""
    return kind if area == DEFAULT_AREA else f"{area} {kind}"


def search_url(area: str, kind: str = DEFAULT_AREA) -> str:
    """Build a Naver destination with exactly one encoded search value."""
    return BSE_URL.format(quote_plus(search_query(area, kind)))


def browser_origin(value: object) -> str | None:
    """Accept only a configured HTTP(S) origin, with no URL credentials or path."""
    if not isinstance(value, str):
        return None
    origin = value.strip()
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in "\\?#" for char in origin):
        return None
    try:
        parts = urlsplit(origin)
        authority = _ORIGIN_AUTHORITY.fullmatch(parts.netloc)
        port = parts.port
        if (
            parts.scheme not in {"http", "https"}
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or authority is None
            or port == 0
        ):
            return None
        host = authority.group("literal")
        if host is not None:
            IPv6Address(authority.group("ipv6"))
        else:
            # Use the same host conversion as aiohttp before validating the target.
            host = URL(origin).raw_host
            if host is None or not host.isascii():
                return None
            if host.replace(".", "").isdigit():
                IPv4Address(host)
            else:
                dns_name = host.removesuffix(".")
                if len(dns_name) > 253 or not all(_DNS_LABEL.fullmatch(label) for label in dns_name.split(".")):
                    return None
        netloc = f"{host}:{port}" if port is not None else host
        return f"{parts.scheme}://{netloc}"
    except ValueError:
        pass
    return None
