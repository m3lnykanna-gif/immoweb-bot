"""Разова перевірка: чи відповідає пошукове API Zimmo запитам з GitHub.
Запуск: Actions -> zimmo-probe -> Run workflow. Бота не зачіпає."""
import asyncio

from zimmo import PROFILES, parse_search_api, search_body, SEARCH_API, HEADERS
import json
from curl_cffi.requests import AsyncSession


async def main():
    for prof in PROFILES:
        async with AsyncSession(impersonate=prof, timeout=30) as s:
            try:
                r = await s.post(SEARCH_API, data=json.dumps(search_body(1)), headers=HEADERS)
            except Exception as e:
                print(f"{prof}: ПОМИЛКА {e}")
                continue
            print(f"{prof}: статус {r.status_code}, {len(r.text or '')} байт")
            if r.status_code == 200:
                data = r.json()
                items = parse_search_api(data)
                print(f"  всього в базі: {data.get('total')}, отримано: {len(items)}")
                for l in items[:5]:
                    print(f"  {l.id}  {l.city}  {l.price} €  спалень {l.bedrooms}  EPC {l.epc}  {l.advertiser}")
            else:
                print("  ", (r.text or "")[:200].replace("\n", " "))


asyncio.run(main())
