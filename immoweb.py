"""Отримання та розбір оголошень оренди з Immoweb."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from curl_cffi.requests import AsyncSession

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.immoweb.be/{lang}/search-results/{stype}/for-rent"


@dataclass
class Listing:
    id: int
    url: str
    property_type: str | None  # APARTMENT / HOUSE ...
    subtype: str | None
    city: str | None
    postal_code: str | None
    address: str | None
    price: float | None
    costs: float | None
    bedrooms: int | None
    surface: int | None
    epc: str | None
    advertiser: str  # "owner" | "agency" | "unknown"
    photo: str | None
    agency: str | None = None
    region: str | None = None
    district: str | None = None
    province: str | None = None
    source: str = "IMMOWEB"


def _get(d: Any, *path, default=None):
    for key in path:
        if not isinstance(d, dict):
            return default
        d = d.get(key)
        if d is None:
            return default
    return d


def _advertiser(raw: dict) -> str:
    """Визначає, хто подав оголошення: власник чи агенція.
    Immoweb пише в customerName "PRIVATE" для власника, інакше назву агенції."""
    name = str(raw.get("customerName") or "").strip()
    if name.upper() == "PRIVATE":
        return "owner"
    if name:
        return "agency"
    if raw.get("customerLogoUrl"):
        return "agency"
    return "unknown"


def _agency_name(raw: dict) -> str | None:
    name = str(raw.get("customerName") or "").strip()
    if name and name.upper() != "PRIVATE":
        return name
    return None


def _epc(raw: dict) -> str | None:
    for path in (
        ("transaction", "certificate"),
        ("transaction", "certificates", "epcScore"),
        ("property", "energy", "epcScore"),
        ("property", "certificate"),
        ("epcScore",),
    ):
        v = _get(raw, *path)
        if isinstance(v, str) and v.strip():
            v = v.strip().upper().replace("_PLUS", "+").replace("PLUS", "+")
            # Буває "A_B" (діапазон) — беремо гірший клас
            if "_" in v:
                v = v.split("_")[-1]
            return v
    return None


def parse_listing(raw: dict, lang: str = "en") -> Listing | None:
    lid = raw.get("id")
    if lid is None:
        return None
    loc = _get(raw, "property", "location", default={}) or {}
    street = loc.get("street")
    number = loc.get("number")
    postal = loc.get("postalCode")
    city = loc.get("locality")
    address = None
    if street:
        address = f"{street} {number}".strip() if number else street
        address = f"{address}, {postal or ''} {city or ''}".strip(" ,")

    price = _get(raw, "price", "mainValue") or _get(raw, "transaction", "rental", "monthlyRentalPrice")
    costs = _get(raw, "transaction", "rental", "monthlyRentalCosts")

    pics = _get(raw, "media", "pictures", default=[]) or []
    photo = None
    if pics and isinstance(pics[0], dict):
        photo = pics[0].get("largeUrl") or pics[0].get("mediumUrl") or pics[0].get("smallUrl")

    return Listing(
        id=int(lid),
        url=f"https://www.immoweb.be/{lang}/classified/{lid}",
        property_type=_get(raw, "property", "type"),
        subtype=_get(raw, "property", "subtype"),
        city=city,
        postal_code=str(postal) if postal else None,
        address=address,
        price=float(price) if isinstance(price, (int, float)) else None,
        costs=float(costs) if isinstance(costs, (int, float)) else None,
        bedrooms=_get(raw, "property", "bedroomCount"),
        surface=_get(raw, "property", "netHabitableSurface"),
        epc=_epc(raw),
        advertiser=_advertiser(raw),
        agency=_agency_name(raw),
        region=loc.get("regionCode") or loc.get("region"),
        district=loc.get("district"),
        province=loc.get("province"),
        photo=photo,
    )


class ImmowebClient:
    def __init__(self, lang: str = "en", search_type: str = "house-and-apartment"):
        self.lang = lang
        self.search_type = search_type
        # impersonate="chrome" — щоб сайт не блокував запити як від бота
        self.session = AsyncSession(impersonate="chrome", timeout=30)

    async def fetch_newest(self, pages: int = 2) -> list[Listing]:
        url = SEARCH_URL.format(lang=self.lang, stype=self.search_type)
        out: list[Listing] = []
        for page in range(1, pages + 1):
            params = {"countries": "BE", "page": page, "orderBy": "newest"}
            r = await self.session.get(
                url, params=params, headers={"Accept": "application/json, text/plain, */*"}
            )
            if r.status_code != 200:
                log.warning("Immoweb відповів %s на сторінці %s", r.status_code, page)
                break
            try:
                data = r.json()
            except Exception:
                log.warning("Immoweb повернув не JSON (можливо, захист від ботів)")
                break
            for raw in data.get("results") or []:
                item = parse_listing(raw, self.lang)
                if item:
                    out.append(item)
        return out

    async def close(self):
        await self.session.close()
