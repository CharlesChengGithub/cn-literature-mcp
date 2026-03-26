import asyncio
from server import search_ncpssd, verify_reference

async def test():
    r = await search_ncpssd("处置效应", field="title", page_size=3)
    print(f"Total: {r['total']}")
    for a in r["articles"]:
        print(f"  [{a['year']}] {a['title']} - {a['journal']}")

    v = await verify_reference(
        title="中国股市处置效应的实证分析",
        author="赵学军",
        year="2001",
    )
    print(f"Verify: {v['verdict']} score={v['score']}")

asyncio.run(test())