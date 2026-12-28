// Tiny view helpers (Software Factory demo project).
export function renderItem(item) {
  return `${item.done ? "[x]" : "[ ]"} ${item.title}`;
}

export function renderList(items) {
  return items.length ? items.map(renderItem).join("\n") : "Nothing to do";
}
