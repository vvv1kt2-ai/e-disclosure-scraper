"""Разбор спорных строк: дополнительные запросы + полные наименования кандидатов."""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.edisclosure_search import EdisclosureSearch  # noqa: E402

# строка -> список запросов
CASES: dict[int, list[str]] = {
    111: ["Рубеж", "Агрофирма Рубеж", "6445005149"],
    128: ["Факультатив", "ФАКУЛЬТАТИВ", "Факультатив ТД"],
    129: ["ПГК", "Первая грузовая компания"],
    135: ["Автобан", "ДСК Автобан", "Дорожная строительная компания Автобан"],
    137: ["Гидромаш", "Гидромаш Лузянина", "ОАО Гидромаш"],
    138: ["Симпл", "СИМПЛ", "Симпл Групп"],
    140: ["ПКБ", "Первое коллекторское бюро", "ПКО ПКБ"],
}

# кандидаты, у которых нужно посмотреть полное имя и ИНН
CHECK_IDS: dict[int, list[int]] = {
    129: [21191, 34262, 36072],
    135: [17364, 7692, 35670],
    137: [27825, 8959],
    138: [38239, 38993, 38997],
    140: [16503, 14943],
}


def main() -> None:
    with EdisclosureSearch() as es:
        for row, queries in CASES.items():
            print(f"\n===== r{row} =====")
            seen: dict[int, dict] = {}
            for q in queries:
                res = es.search(q)
                print(f"  запрос «{q}» -> {len(res)}")
                for item in res[:8]:
                    seen.setdefault(item["id"], item)
                    print(f"      {item['id']:<7} {item['name'][:44]:<46} "
                          f"{item['region'][:24]:<26} last={item['last_activity']} docs={item['doc_count']}")
                time.sleep(0.6)

        for row, ids in CHECK_IDS.items():
            print(f"\n----- r{row}: реквизиты кандидатов -----")
            for cid in ids:
                info = es.company_info(cid)
                print(f"  {cid:<7} ИНН={info.get('inn',''):<12} {info.get('short_name','')[:34]:<36} | "
                      f"{info.get('full_name','')[:70]}")
                time.sleep(0.6)


if __name__ == "__main__":
    main()
