"""Фільтри користувача."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from immoweb import Listing

EPC_ORDER = ["A++", "A+", "A", "B", "C", "D", "E", "F", "G"]

REGIONS = {"FLANDERS": "Фландрія", "WALLONIA": "Валлонія", "BRUSSELS": "Брюссель"}
_REGION_ALIASES = {"FLANDERS": "FLANDERS", "VLAANDEREN": "FLANDERS", "FLANDRE": "FLANDERS",
                   "WALLONIE": "WALLONIA", "WALLONIA": "WALLONIA", "WALLONIË": "WALLONIA",
                   "BRUSSELS": "BRUSSELS", "BRUXELLES": "BRUSSELS", "BRUSSEL": "BRUSSELS"}


def listing_region(l: Listing) -> str | None:
    """Регіон оголошення: FLANDERS / WALLONIA / BRUSSELS (з сайту або за поштовим індексом)."""
    r = _REGION_ALIASES.get(str(l.region or "").upper())
    if r:
        return r
    try:
        p = int(str(l.postal_code)[:4])
    except (TypeError, ValueError):
        return None
    if 1000 <= p <= 1299:
        return "BRUSSELS"
    if 1300 <= p <= 1499 or 4000 <= p <= 7999:
        return "WALLONIA"
    if 1500 <= p <= 3999 or 8000 <= p <= 9999:
        return "FLANDERS"
    return None


@dataclass
class Filters:
    price_min: int | None = None
    price_max: int | None = None
    cities: list[str] = field(default_factory=list)  # назви або поштові індекси
    bedrooms_min: int | None = None
    bedrooms_max: int | None = None
    epc_max: str | None = None  # найгірший прийнятний клас, напр. "C"
    property_type: str | None = None  # None / "APARTMENT" / "HOUSE"
    advertiser: str | None = None  # None / "owner" / "agency"
    regions: list[str] = field(default_factory=list)  # [] = усі; FLANDERS / WALLONIA / BRUSSELS

    @classmethod
    def from_dict(cls, d: dict) -> "Filters":
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict:
        return asdict(self)

    # Якщо в оголошенні поле не вказане — воно проходить фільтр (щоб не пропустити варіанти).
    def match(self, l: Listing) -> bool:
        if l.price is not None:
            if self.price_min is not None and l.price < self.price_min:
                return False
            if self.price_max is not None and l.price > self.price_max:
                return False
        if self.regions:
            r = listing_region(l)
            if r and r not in self.regions:
                return False
        if self.cities:
            wanted = {c.strip().lower() for c in self.cities}
            have = {(l.city or "").lower(), (l.postal_code or "").lower()}
            if not wanted & have:
                return False
        if l.bedrooms is not None:
            if self.bedrooms_min is not None and l.bedrooms < self.bedrooms_min:
                return False
            if self.bedrooms_max is not None and l.bedrooms > self.bedrooms_max:
                return False
        if self.epc_max and l.epc in EPC_ORDER and self.epc_max in EPC_ORDER:
            if EPC_ORDER.index(l.epc) > EPC_ORDER.index(self.epc_max):
                return False
        if self.property_type and l.property_type and l.property_type != self.property_type:
            return False
        if self.advertiser and l.advertiser != "unknown" and l.advertiser != self.advertiser:
            return False
        return True

    def describe(self) -> str:
        def rng(a, b, unit=""):
            if a is None and b is None:
                return "будь-яка"
            if a is None:
                return f"до {b}{unit}"
            if b is None:
                return f"від {a}{unit}"
            return f"{a}–{b}{unit}"

        types = {None: "усі", "APARTMENT": "квартира", "HOUSE": "будинок"}
        advs = {None: "усі", "owner": "тільки власник", "agency": "тільки агенції"}
        return (
            f"💶 Ціна: {rng(self.price_min, self.price_max, ' €')}\n"
            f"🗺 Регіон: {', '.join(REGIONS.get(r, r) for r in self.regions) if self.regions else 'усі'}\n"
            f"🏙 Міста: {', '.join(self.cities) if self.cities else 'усі'}\n"
            f"🛏 Спальні: {rng(self.bedrooms_min, self.bedrooms_max)}\n"
            f"⚡️ EPC: {'не гірше ' + self.epc_max if self.epc_max else 'будь-який'}\n"
            f"🏠 Тип: {types.get(self.property_type, self.property_type)}\n"
            f"👤 Від кого: {advs.get(self.advertiser, self.advertiser)}"
        )


def parse_range(text: str) -> tuple[int | None, int | None]:
    """'800-1500' -> (800,1500); '1500' -> (None,1500) для ціни; '-' або '0' -> (None,None)."""
    t = text.replace(" ", "").replace("€", "")
    if t in ("-", "0", ""):
        return None, None
    m = re.fullmatch(r"(\d+)?[-–](\d+)?", t)
    if m:
        a, b = m.groups()
        return (int(a) if a else None), (int(b) if b else None)
    if t.isdigit():
        return None, int(t)
    raise ValueError(text)
