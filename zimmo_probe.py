"""Разова перевірка: які адреси Zimmo відповідають запитам з GitHub.
Запуск: Actions -> zimmo-probe -> Run workflow. Бота не зачіпає."""
import asyncio
import re

from curl_cffi.requests import AsyncSession

W = "https://www.zimmo.be"
URLS = [
    W + "/",
    W + "/nl/zoek/te-huur/filter?category=HOUSE,APARTMENT",
    W + "/robots.txt",
    W + "/sitemap.xml",
    W + "/js/main-F7AL5USZ.js",
    W + "/js/listing-result.routes-G8yAsTIK.js",
    "https://search-api.zimmo.be/",
    "https://search-api.zimmo.be/v1/search",
    "https://search-api.zimmo.be/search",
    "https://search-api.zimmo.be/api/search",
    "https://backend-api.zimmo.be/",
    "https://config.zimmo.be/",
    "https://my.zimmo.be/",
    "https://files.zimmo.be/",
]
PROFILES = ["chrome", "safari_ios"]
API_RE = re.compile(r'["\'`](/[a-zA-Z0-9_\-/{}$.]*(?:search|listing|estate|result)[a-zA-Z0-9_\-/{}$.]*)["\'`]')


async def main():
    found_js = []
    for prof in PROFILES:
        print(f"\n===== профіль {prof} =====")
        async with AsyncSession(impersonate=prof, timeout=30) as s:
            for u in URLS:
                try:
                    r = await s.get(u, headers={"Accept-Language": "nl-BE,nl;q=0.9"})
                    body = r.text or ""
                    snippet = re.sub(r"\s+", " ", body[:150])
                    print(f"{r.status_code}  {len(body):>8}  {u}  | {snippet}")
                    if r.status_code == 200 and u.endswith(".js"):
                        found_js.append(body)
                    if r.status_code == 200 and u.endswith("robots.txt"):
                        print("ROBOTS:\n" + body[:1500])
                except Exception as e:
                    print(f"ERR  {u}  {e}")
    paths = set()
    for js in found_js:
        paths.update(API_RE.findall(js))
        for m in re.finditer(r"search-api.{0,200}", js):
            print("JS-SEARCH:", m.group(0)[:200])
    if paths:
        print("\nМОЖЛИВІ API-ШЛЯХИ:")
        for p in sorted(paths)[:80]:
            print("  ", p)


asyncio.run(main())
