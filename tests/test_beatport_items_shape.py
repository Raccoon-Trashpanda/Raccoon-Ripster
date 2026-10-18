"""Beatport v4 кладёт списки в `results` (поиск — в ключ раздела, списком).

До 17.10.2026 код читал только `data`: сверка лейблов падала на каждом лейбле
(`'list' object has no attribute 'get'`), а треки релиза, «грядущие» и жанры
приходили пустыми. `_items` обязан принимать все формы, не теряя данных.
"""
from ripster.routes.beatport import _items


def test_results_key():
    assert _items({"results": [1, 2], "count": 2}) == [1, 2]


def test_legacy_data_key():
    assert _items({"data": [3]}) == [3]


def test_plain_list_from_search_section():
    assert _items([{"id": 1857}]) == [{"id": 1857}]


def test_garbage_is_empty():
    assert _items(None) == [] and _items({}) == [] and _items("x") == []
