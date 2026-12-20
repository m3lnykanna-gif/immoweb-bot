"""Розбір оголошень оренди з Zimmo.

Zimmo вбудовує всі дані оголошення в сторінку як JSON
(<script id="ng-state">, ключ LISTING_DETAIL_<код>). Структуру взято
з реальної сторінки оголошення.
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
import time

from curl_cffi.requests import AsyncSession

from immoweb import Listing, _get

log = logging.getLogger(__name__)

# Код провінції (NIS) -> назва, як на Immoweb (щоб працював переклад у bot.py)
PROVINCES = {
    "10000": "Antwerp", "20001": "Flemish Brabant", "20002": "Walloon Brabant",
    "30000": "West Flanders", "40000": "East Flanders", "50000": "Hainaut",
    "60000": "Liège", "70000": "Limburg", "80000": "Luxembourg",
    "90000": "Namur", "04000": "Brussels",
}

# Перші дві цифри коду громади (NIS) -> округ (arrondissement)
DISTRICTS = {
    "11": "Antwerp", "12": "Mechelen", "13": "Turnhout", "21": "Brussels",
    "23": "Halle-Vilvoorde", "24": "Leuven", "25": "Nivelles", "31": "Brugge",
    "32": "Diksmuide", "33": "Ieper", "34": "Kortrijk", "35": "Oostende",
    "36": "Roeselare", "37": "Tielt", "38": "Veurne", "41": "Aalst",
    "42": "Dendermonde", "43": "Eeklo", "44": "Gent", "45": "Oudenaarde",
    "46": "Sint-Niklaas", "51": "Ath", "52": "Charleroi", "53": "Mons",
    "54": "Mouscron", "55": "Soignies", "56": "Thuin", "57": "Tournai",
    "58": "La Louvière", "61": "Huy", "62": "Liège", "63": "Verviers",
    "64": "Waremme", "71": "Hasselt", "72": "Maaseik", "73": "Tongeren",
    "81": "Arlon", "82": "Bastogne", "83": "Marche-en-Famenne",
    "84": "Neufchâteau", "85": "Virton", "91": "Dinant", "92": "Namur",
    "93": "Philippeville",
}

AGENCY_SELLERS = ("BROKER", "AGEN", "NOTAR", "PROMOT", "DEVELOP", "PROFESSIONAL")
OWNER_SELLERS = ("OWNER", "PRIVATE", "PARTICULIER", "INDIVIDUAL")


def region_from_postcode(postal: str | None) -> str | None:
    """Регіон Бельгії за поштовим індексом."""
    try:
        p = int(str(postal)[:4])
    except (TypeError, ValueError):
        return None
    if 1000 <= p <= 1299:
        return "BRUSSELS"
    if 1300 <= p <= 1499 or 4000 <= p <= 7999:
        return "WALLONIE"
    if 1500 <= p <= 3999 or 8000 <= p <= 9999:
        return "FLANDERS"
    return None


def _advertiser(estate: dict, dealer: dict | None) -> str:
    sold_by = str(estate.get("soldBy") or "").upper()
    if any(k in sold_by for k in OWNER_SELLERS):
        return "owner"
    if any(k in sold_by for k in AGENCY_SELLERS):
        return "agency"
    if isinstance(dealer, dict) and dealer.get("name"):
        return "agency"
    return "unknown"


def _epc(label) -> str | None:
    """'A_PLUS' -> 'A+', 'A_PLUS_PLUS' -> 'A++'."""
    if not label:
        return None
    s = str(label).upper().replace("_PLUS", "+").replace("PLUS", "+").replace("_", "")
    return s or None


def _bedrooms(d: dict, estate: dict):
    beds = _get(d, "enriched", "bedrooms")
    if beds is not None:
        return beds
    n = sum(1 for x in estate.get("layout") or [] if str(x.get("spaceType", "")).upper() == "BEDROOM")
    return n or None


def parse_detail(d: dict) -> Listing | None:
    """Перетворює об'єкт LISTING_DETAIL_<код> на Listing."""
    estate = d.get("estate") or {}
    loc = estate.get("location") or {}
    code = _get(d, "extra", "zimmoCode") or _get(d, "extra", "code")
    if not code:
        return None
    dealer = d.get("dealer")

    city = (_get(loc, "locality", "nl") or _get(loc, "locality", "en") or "").strip() or None
    postal = loc.get("postalCode")
    street = " ".join(str(x) for x in (loc.get("street"), loc.get("streetNumber")) if x)
    if street and loc.get("streetBus"):
        street += f" bus {loc['streetBus']}"
    address = ", ".join(x for x in (street, f"{postal or ''} {city or ''}".strip()) if x) or None

    areas = {a.get("level"): str(a.get("code")) for a in loc.get("administrativeAreas") or []}
    province = PROVINCES.get(areas.get(6, ""))
    district = DISTRICTS.get(areas.get(8, "")[:2]) if areas.get(8) else None

    images = _get(d, "files", "images", default=[]) or []
    photo = None
    if images:
        th = images[0].get("thumbnails") or {}
        photo = th.get("z-detail-large") or th.get("z-result") or th.get("z-detail")
    photo = photo or _get(d, "enriched", "mainImageUrl")

    url = (_get(d, "enriched", "detailPageUrl", "nl")
           or f"https://www.zimmo.be/nl/{code}")

    return Listing(
        id=f"zimmo:{code}",
        url=url,
        property_type=estate.get("type"),
        subtype=estate.get("subType"),
        city=city.title() if city and city.isupper() else city,
        postal_code=str(postal) if postal else None,
        address=address,
        price=_get(estate, "price", "value"),
        costs=_get(estate, "commonCost", "money", "value") or _get(estate, "monthlyCosts", "value"),
        bedrooms=_bedrooms(d, estate),
        surface=_get(estate, "floorspaceSurface", "value"),
        epc=_epc(_get(estate, "certificate", "epcCertificate", "energyLabel")),
        advertiser=_advertiser(estate, dealer),
        photo=photo,
        agency=dealer.get("name") if isinstance(dealer, dict) else None,
        region=region_from_postcode(postal),
        district=district,
        province=province,
        source="ZIMMO",
    )


_STATE_RE = re.compile(r'<script id="ng-state" type="application/json">(.*?)</script>', re.S)


def parse_detail_page(html: str) -> list[Listing]:
    """Дістає всі оголошення з HTML-сторінки Zimmo."""
    m = _STATE_RE.search(html)
    if not m:
        return []
    state = json.loads(m.group(1))
    out = []
    for key, val in state.items():
        if key.startswith("LISTING_DETAIL_") and isinstance(val, dict):
            l = parse_detail(val)
            if l:
                out.append(l)
    return out


# ---------- сторінка пошуку (список оголошень) ----------

BASE = "https://www.zimmo.be"
SEARCH_URL = BASE + "/nl/zoek/te-huur/filter"
TYPE_MAP = {"huis": "HOUSE", "appartement": "APARTMENT"}

_CARD_RE = re.compile(r"<zimmo-listing\b(.*?)</zimmo-listing>", re.S)
_HREF_RE = re.compile(r'href="(/nl/[^"/]+-(\d{4})/te-huur/([a-z-]+)/([A-Z0-9]+))"')
_ADDR_RE = re.compile(r"<address[^>]*>(.*?)</address>", re.S)
_PRICE_RE = re.compile(r'class="amount".*?<span[^>]*>\s*€(?:&nbsp;|\s|\xa0)*([\d.]+)', re.S)
_BEDS_RE = re.compile(r"aantal slaapkamers is (\d+)")
_SURF_RE = re.compile(r"woonoppervlakte is (\d+)")
_EPC_RE = re.compile(r"energielabel is (?:EPC|PEB|EPB) ([A-G](?:\+*))")
_LOGO_RE = re.compile(r'class="logo[^"]*">.*?<img[^>]*alt="([^"]*?) logo"', re.S)
_IMG_RE = re.compile(r'<img[^>]*class="main-image"[^>]*src="([^"]+)"', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _text(s: str) -> str:
    return " ".join(_html.unescape(_TAG_RE.sub(" ", s)).split())


def parse_search_page(page: str) -> list[Listing]:
    """Розбирає картки оголошень зі сторінки пошуку Zimmo (у порядку на сторінці)."""
    out: list[Listing] = []
    for card in _CARD_RE.findall(page):
        m = _HREF_RE.search(card)
        if not m:
            continue
        path, postal, type_slug, code = m.groups()
        street = city = None
        a = _ADDR_RE.search(card)
        if a:
            parts = re.split(r"<br[^>]*>", a.group(1), maxsplit=1)
            street = _text(parts[0]) or None
            if street and "op aanvraag" in street.lower():
                street = None
            if len(parts) > 1:
                city = re.sub(r"^\d{4}\s*", "", _text(parts[1])) or None
        address = ", ".join(x for x in (street, f"{postal} {city or ''}".strip()) if x)
        price = None
        p = _PRICE_RE.search(card)
        if p:
            price = float(p.group(1).replace(".", ""))
        beds = _BEDS_RE.search(card)
        surf = _SURF_RE.search(card)
        epc = _EPC_RE.search(card)
        logo = _LOGO_RE.search(card)
        img = _IMG_RE.search(card)
        agency = _html.unescape(logo.group(1)) if logo else None
        out.append(Listing(
            id=f"zimmo:{code}",
            url=BASE + path,
            property_type=TYPE_MAP.get(type_slug),
            subtype=type_slug.upper(),
            city=city,
            postal_code=postal,
            address=address or None,
            price=price,
            costs=None,
            bedrooms=int(beds.group(1)) if beds else None,
            surface=int(surf.group(1)) if surf else None,
            epc=epc.group(1) if epc else None,
            advertiser="agency" if agency else "unknown",
            photo=_html.unescape(img.group(1)) if img else None,
            agency=agency,
            region=region_from_postcode(postal),
            source="ZIMMO",
        ))
    return out


# Zimmo блокує www.zimmo.be для GitHub (403), але сам сайт бере дані з
# search-api.zimmo.be — туди звертаємося напряму, як браузер.
SEARCH_API = "https://search-api.zimmo.be/listings/search?zimmo-build=1"
# Анонімний токен (як у будь-якого відвідувача сайту): живе 24 год, бот бере новий сам.
TOKEN_API = "https://user-api.zimmo.be/token/anonymous"
PAGE_SIZE = 50
PROFILES = ["chrome", "safari", "firefox", "edge"]
HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "nl-BE,nl;q=0.9,en;q=0.8",
    "Content-Type": "application/json",
    "Origin": BASE,
    "Referer": BASE + "/",
}
BACKOFF_SECONDS = 30 * 60  # після блокування — пауза 30 хв, щоб не спамити сайт і журнал


def search_body(page: int) -> dict:
    return {
        "filter": {"status": {"in": ["TO_RENT"]}, "category": {"in": ["HOUSE", "APARTMENT"]}},
        "paging": {"from": (page - 1) * PAGE_SIZE, "size": PAGE_SIZE},
        "sorting": [{"order": "DESC", "type": "RANKING_SCORE"}],
    }


def parse_search_api(data: dict) -> list[Listing]:
    out = []
    for item in data.get("listings") or []:
        try:
            l = parse_detail(item)
        except Exception as exc:
            log.warning("Zimmo: не вдалося розібрати оголошення: %s", exc)
            continue
        if l:
            out.append((item.get("createdAt") or "", l))
    out.sort(key=lambda x: x[0], reverse=True)  # найновіші першими
    return [l for _, l in out]


def _jwt_exp(token: str) -> float:
    """Час завершення дії токена (поле exp)."""
    import base64
    try:
        part = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("exp", 0))
    except Exception:
        return 0.0


def _find_token(data) -> str | None:
    """Шукає JWT у відповіді, хоч би як називалось поле."""
    if isinstance(data, str):
        return data if data.startswith("eyJ") and data.count(".") == 2 else None
    if isinstance(data, dict):
        for k in ("token", "jwt", "accessToken", "access_token"):
            t = _find_token(data.get(k))
            if t:
                return t
        for v in data.values():
            t = _find_token(v)
            if t:
                return t
    return None


def _token_bodies() -> list[dict]:
    """Варіанти тіла запиту — як надсилає сайт (поля взято з самого токена)."""
    import uuid
    dev, ident, sess = (str(uuid.uuid4()) for _ in range(3))
    return [
        {"channel": "web", "deviceId": dev, "identifiableDeviceId": ident, "sessionId": sess},
        {"channel": "web", "deviceId": dev, "identifiableDeviceId": ident},
        {"channel": "web", "deviceId": dev},
        {"channel": "web"},
        {"channel": "WEB", "deviceId": dev},
        {"channel": "web", "device": {"id": dev}},
    ]


async def fetch_anonymous_token(session, verbose: bool = False) -> tuple[str | None, int, str]:
    """Повертає (токен, статус, відповідь). Перебирає варіанти тіла, поки якийсь не спрацює."""
    status, text = 0, ""
    for body in _token_bodies():
        r = await session.post(TOKEN_API, data=json.dumps(body), headers=HEADERS)
        status, text = r.status_code, (r.text or "")[:600]
        token = None
        try:
            token = _find_token(r.json())
        except Exception:
            pass
        if not token:
            try:
                token = session.cookies.get("jwt")
            except Exception:
                token = None
        if verbose:
            print(f"   поля {sorted(body)} -> {status} {'ТОКЕН Є' if token else text}")
        if token:
            return token, status, text
        if status not in (400, 422):
            break
    return None, status, text


class ZimmoClient:
    def __init__(self):
        self._profile = 0
        self._blocked_until = 0.0
        self._token: str | None = None
        self._token_exp = 0.0
        self.session = AsyncSession(impersonate=PROFILES[0], timeout=30)

    async def _ensure_token(self, force: bool = False) -> str | None:
        if not force and self._token and time.time() < self._token_exp - 600:
            return self._token
        token, status, text = await fetch_anonymous_token(self.session)
        if not token:
            log.warning("Zimmo: не вдалося отримати токен (%s): %s", status, text)
            return None
        self._token, self._token_exp = token, _jwt_exp(token) or time.time() + 3600
        return token

    async def _switch_profile(self):
        await self.session.close()
        self._profile = (self._profile + 1) % len(PROFILES)
        self.session = AsyncSession(impersonate=PROFILES[self._profile], timeout=30)

    async def _post(self, body: dict) -> dict | None:
        if time.time() < self._blocked_until:
            return None
        r = None
        for attempt in range(2):
            token = await self._ensure_token(force=attempt > 0)
            headers = dict(HEADERS)
            if token:
                headers["Authorization"] = f"Bearer {token}"
                headers["Cookie"] = f"jwt={token}"
            r = await self.session.post(SEARCH_API, data=json.dumps(body), headers=headers)
            if r.status_code == 200:
                try:
                    return r.json()
                except Exception:
                    log.warning("Zimmo: відповідь не JSON: %s", (r.text or "")[:200])
                    return None
            if r.status_code == 401 and attempt == 0:
                self._token = None  # токен застарів — візьмемо новий
                continue
            if r.status_code in (403, 429) and attempt == 0:
                await self._switch_profile()
                continue
            break
        log.warning("Zimmo відповів %s — пауза %s хв", r.status_code, BACKOFF_SECONDS // 60)
        self._blocked_until = time.time() + BACKOFF_SECONDS
        return None

    async def fetch_newest(self, pages: int = 1) -> list[Listing]:
        out: list[Listing] = []
        for page in range(1, pages + 1):
            data = await self._post(search_body(page))
            if not data:
                break
            items = parse_search_api(data)
            if not items:
                break
            out.extend(items)
        return out

    async def enrich(self, l: Listing) -> Listing:
        """Пошукове API вже віддає всі дані (власник/агенція, округ, EPC) — нічого не докачуємо."""
        return l

    async def close(self):
        await self.session.close()
