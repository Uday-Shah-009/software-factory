export function render(tasks) {
  return tasks.map((t) => `<li>${t.title}</li>`).join("");
}
