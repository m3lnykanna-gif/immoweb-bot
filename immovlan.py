"""Отримання та розбір оголошень оренди з Immovlan.

Сторінка пошуку immovlan.be/nl/vastgoed рендериться на сервері: кожне
оголошення — це <article class="v3-search-card"> і одразу після нього
<script type="application/ld+json"> з ціною, адресою, спальнями, EPC та
агенцією. Порядок за замовчуванням — «Recente zoekertjes» (новіші першими).
"""
from __future__ import annotations

import html as _html
import json
import logging
import re

from curl_cffi.requests import AsyncSession

from immoweb import Listing, _get
from zimmo import region_from_postcode

log = logging.getLogger(__name__)

BASE = "https://immovlan.be"
SEARCH_URL = BASE + "/nl/vastgoed"
SEARCH_PARAMS = {
    "transactiontypes": "te-huur",
    "propertytypes": "huis,appartement",
}

TYPE_MAP = {"house": "HOUSE", "appartment": "APARTMENT", "apartment": "APARTMENT"}
HOUSE_SLUGS = {"huis", "villa", "bungalow", "chalet", "fermette", "herenhuis", "kasteel",
               "huis-gemengd-gebruik"}
AGENCY_TYPES = ("estateagent", "promotor", "notar", "developer", "builder")


def province_from_postcode(postal: str | None) -> str | None:
    """Провінція Бельгії за поштовим індексом (назви як на Immoweb)."""
    try:
        p = int(str(postal)[:4])
    except (TypeError, ValueError):
        return None
    for lo, hi, name in (
        (1000, 1299, "Brussels"), (1300, 1499, "Walloon Brabant"),
        (1500, 1999, "Flemish Brabant"), (2000, 2999, "Antwerp"),
        (3000, 3499, "Flemish Brabant"), (3500, 3999, "Limburg"),
        (4000, 4999, "Liège"), (5000, 5999, "Namur"), (6000, 6599, "Hainaut"),
        (6600, 6999, "Luxembourg"), (7000, 7999, "Hainaut"),
        (8000, 8999, "West Flanders"), (9000, 9999, "East Flanders"),
    ):
        if lo <= p <= hi:
            return name
    return None


_ARTICLE_SPLIT = re.compile(r"(?=<article\b)")
_DATA_URL_RE = re.compile(r'<article[^>]*data-url="([^"]+)"', re.S)
_URL_PARTS_RE = re.compile(r"/detail/([a-z-]+)/te-huur/(\d{4})/[^/]+/([a-z0-9]+)", re.I)
_PRICE_RE = re.compile(r'class="v3-search-card-price">([^<]+)<')
_COSTS_RE = re.compile(r'class="v3-search-card-price-maintenance"[^>]*>\s*\(\+\s*([\d\s.,\u202f]+)')
_POSTAL_RE = re.compile(r'itemprop="postalCode">\s*([^<]+?)\s*<')
_CITY_RE = re.compile(r'itemprop="addressLocality">\s*([^<]+?)\s*<')
_PILL_RE = re.compile(r'class="v3-search-card-pill">\s*<strong>([^<]+)</strong>\s*([^<]*)<', re.S)
_OWNER_RE = re.compile(r'class="v3-search-card-owner".*?<img[^>]*alt="([^"]*)"', re.S)
_USERTYPE_RE = re.compile(r'data-value-prouser-types?="([^"]*)"')
_IMG_RE = re.compile(r'data-src="([^"]+/thumbnail[^"]*)"')
_WATERMARK_RE = re.compile(r'v3-epc-watermark\s+(?:Flanders|Wallonia|Brussels)(?:Single)?([A-G])(Plus*)?')
_LD_RE = re.compile(r'<script type="application/ld(?:&#x2B;|\+)json">(.*?)</script>', re.S)


def _num(s: str | None) -> float | None:
    if not s:
        return None
    d = re.sub(r"[^\d]", "", _html.unescape(s))
    return float(d) if d else None


def _ld(chunk: str) -> dict:
    for raw in _LD_RE.findall(chunk):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "RealEstateListing":
            return data
    return {}


def parse_search_page(page: str) -> list[Listing]:
    """Розбирає картки оголошень зі сторінки пошуку Immovlan (у порядку на сторінці)."""
    out: list[Listing] = []
    promo: list[Listing] = []  # платні "підняті" оголошення (upsell) — Immovlan закріплює їх нагорі
    seen: set[str] = set()
    for chunk in _ARTICLE_SPLIT.split(page)[1:]:
        is_promo = "v3-search-card-upsell" in chunk[:chunk.find(">")]
        chunk = chunk.split('<nav class="v3-pagination"', 1)[0]
        m = _DATA_URL_RE.search(chunk)
        if not m:
            continue
        url = _html.unescape(m.group(1))
        parts = _URL_PARTS_RE.search(url)
        if not parts:
            continue
        slug, postal, code = parts.group(1).lower(), parts.group(2), parts.group(3).upper()
        if code in seen:
            continue
        seen.add(code)

        ld = _ld(chunk)
        prop = ld.get("mainEntity") or {}
        extra = {p.get("propertyID"): p.get("value") for p in prop.get("additionalProperty") or []
                 if isinstance(p, dict)}
        offer = ld.get("offers") or {}

        city_m = _CITY_RE.search(chunk)
        city = _html.unescape(city_m.group(1)) if city_m else _get(prop, "address", "addressLocality")
        pc_m = _POSTAL_RE.search(chunk)
        postal = (pc_m.group(1) if pc_m else None) or _get(prop, "address", "postalCode") or postal

        price = offer.get("price")
        if price is None:
            pm = _PRICE_RE.search(chunk)
            price = _num(pm.group(1)) if pm else None
        cm = _COSTS_RE.search(chunk)
        costs = _num(cm.group(1)) if cm else None

        beds = prop.get("numberOfBedrooms")
        surface = None
        for val, label in _PILL_RE.findall(chunk):
            label = _html.unescape(label).strip().lower()
            val_t = _html.unescape(val).strip()
            if beds is None and label.startswith("slaapkamer"):
                beds = int(_num(val_t) or 0)
            elif label.startswith("m²") and surface is None:  # «89 m²», а не «2 m² Terras»
                surface = int(_num(val_t) or 0) or None

        epc = extra.get("energyPerformanceCertificate")
        if not epc:
            wm = _WATERMARK_RE.search(chunk)
            if wm:
                epc = wm.group(1) + "+" * len((wm.group(2) or "").replace("Plus", "+"))

        agency_m = _OWNER_RE.search(chunk)
        agency = _html.unescape(agency_m.group(1)).strip() if agency_m else None
        agency = agency or _get(offer, "offeredBy", "name")
        utypes = " ".join(_USERTYPE_RE.findall(chunk)).lower()
        if re.search(r"particulier|privé|private|owner", utypes):
            adv = "owner"
        elif agency or any(t in utypes for t in AGENCY_TYPES):
            adv = "agency"
        else:
            adv = "unknown"

        ptype = TYPE_MAP.get(str(extra.get("propertyType") or "").lower())
        if not ptype:
            ptype = "HOUSE" if slug in HOUSE_SLUGS else "APARTMENT"
        img = _IMG_RE.search(chunk)

        (promo if is_promo else out).append(Listing(
            id=f"immovlan:{code}",
            url=url,
            property_type=ptype,
            subtype=slug.upper(),
            city=city,
            postal_code=str(postal) if postal else None,
            address=f"{postal} {city}".strip() if city else str(postal),
            price=float(price) if price is not None else None,
            costs=costs,
            bedrooms=int(beds) if beds is not None else None,
            surface=surface,
            epc=epc,
            advertiser=adv,
            photo=_html.unescape(img.group(1)) if img else None,
            agency=agency if adv == "agency" else None,
            region=region_from_postcode(postal),
            province=province_from_postcode(postal),
            source="IMMOVLAN",
        ))
    return out + promo  # підняті — в кінець, щоб не заважали /last


class ImmovlanClient:
    def __init__(self):
        self.session = AsyncSession(impersonate="chrome", timeout=30)

    async def fetch_newest(self, pages: int = 1) -> list[Listing]:
        out: list[Listing] = []
        for page in range(1, pages + 1):
            params = dict(SEARCH_PARAMS)
            if page > 1:
                params["page"] = page
            r = await self.session.get(SEARCH_URL, params=params,
                                       headers={"Accept-Language": "nl-BE,nl;q=0.9"})
            if r.status_code != 200:
                log.warning("Immovlan відповів %s", r.status_code)
                break
            items = parse_search_page(r.text)
            if not items:
                log.warning("Immovlan: на сторінці %s не знайдено оголошень (можливо, захист від ботів)", page)
                break
            out.extend(items)
        return out

    async def close(self):
        await self.session.close()
