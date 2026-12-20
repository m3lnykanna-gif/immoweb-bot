"""Разова перевірка Zimmo з GitHub: токен + пошук.
Запуск: Actions -> zimmo-probe -> Run workflow. Бота не зачіпає."""
import asyncio
import json

from curl_cffi.requests import AsyncSession

from zimmo import HEADERS, SEARCH_API, ZimmoClient, fetch_anonymous_token, parse_search_api, search_body


async def main():
    async with AsyncSession(impersonate="chrome", timeout=30) as s:
        token, status, text = await fetch_anonymous_token(s)
        print(f"1) Токен: статус {status}, отримано: {'ТАК' if token else 'НІ'}")
        if not token:
            print("   відповідь:", text)
            return
        variants = {
            "cookie": {"Cookie": f"jwt={token}"},
            "bearer": {"Authorization": f"Bearer {token}"},
        }
        for name, extra in variants.items():
            async with AsyncSession(impersonate="chrome", timeout=30) as s2:
                r = await s2.post(SEARCH_API, data=json.dumps(search_body(1)), headers={**HEADERS, **extra})
                print(f"2) Пошук ({name}): статус {r.status_code}  {(r.text or '')[:80] if r.status_code != 200 else ''}")

    print("3) Як у боті:")
    z = ZimmoClient()
    items = await z.fetch_newest(1)
    print(f"   отримано оголошень: {len(items)}")
    for l in items[:5]:
        print(f"   {l.id}  {l.city}  {l.price} €  спалень {l.bedrooms}  EPC {l.epc}  {l.advertiser}")
    await z.close()


asyncio.run(main())
