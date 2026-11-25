"""Ручные решения по спорным строкам -> data/edisclosure_facts.json.

Заполняется по результатам проверки карточек (ИНН сверен с реквизитами
на e-disclosure). Нужен, потому что автоматический выбор по названию
ошибается на коротких именах (СТМ, ВИС, ПКБ, Рестор).
"""
from __future__ import annotations

import json
from pathlib import Path

FACTS = Path("data/edisclosure_facts.json")

# строка -> (id карточки, краткое наименование, ИНН с карточки, комментарий)
OVERRIDES: dict[int, tuple[int, str, str, str]] = {
    129: (34262, 'АО "ПГК"', "7725806898",
          "два юрлица «ПГК»; взят действующий (активность 29.10.2026), ИНН сверить с учётным"),
    133: (13378, 'АО "СТМ"', "6672241304", "АО «СТМ» (Екатеринбург), активная карточка"),
    134: (38241, "ООО «ВИС ФИНАНС»", "4705081944", "ИНН совпадает с таблицей"),
    135: (35670, 'АО "АВТОБАН-Финанс"', "7708813750",
          "в таблице стоит ссылка на сайт Автобана; взят эмитент выпусков — сверить"),
    138: (38993, 'ООО КОМПАНИЯ "СИМПЛ"', "7711078582",
          "группа Simple: несколько юрлиц, выбран действующий — сверить"),
    140: (14943, 'НАО ПКО "ПКБ"', "2723115222", "ПКБ = Первое коллекторское бюро"),
    142: (38419, 'ООО "реСтор"', "7709678550", "активная карточка, ИНН с карточки"),
}

# строки, где карточку найти не удалось
NOT_FOUND = {128: "карточка на e-disclosure не найдена (нет совпадений по названию)",
             137: "«Гидромаш» Н.Новгород на e-disclosure не найден; карточки-тёзки не подходят"}


def main() -> None:
    facts = json.loads(FACTS.read_text(encoding="utf-8"))
    for row, (cid, name, inn, note) in OVERRIDES.items():
        t = facts.setdefault(str(row), {})
        t.update({
            "company_id": cid,
            "link": f"https://www.e-disclosure.ru/portal/files.aspx?id={cid}&type=3",
            "card_name": name,
            "inn": inn,
            "status": "ok",
            "override_note": note,
        })
    for row, note in NOT_FOUND.items():
        t = facts.setdefault(str(row), {})
        t.update({"status": "not_found", "company_id": None, "link": None,
                  "override_note": note})
    FACTS.write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"обновлено строк: {len(OVERRIDES) + len(NOT_FOUND)}")


if __name__ == "__main__":
    main()
