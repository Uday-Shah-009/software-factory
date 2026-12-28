"""Tiny in-memory todo store (Software Factory demo project)."""
_items = []

def add(title):
    title = " ".join(str(title).split())
    if not title:
        raise ValueError("title is required")
    item = {"id": len(_items) + 1, "title": title, "done": False}
    _items.append(item)
    return item

def all_items():
    return list(_items)

def reset():
    _items.clear()
