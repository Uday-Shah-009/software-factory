// Integration tests: the real Express app against the local test database (TEST_DATABASE_URL).
process.env.DATABASE_URL = process.env.TEST_DATABASE_URL;
const test = require("node:test");
const assert = require("node:assert");
const { app, prisma } = require("../src/app.js");

let server, base;
test.before(async () => {
  server = app.listen(0, "127.0.0.1");
  await new Promise((r) => server.once("listening", r));
  base = `http://127.0.0.1:${server.address().port}`;
  await prisma.task.deleteMany();
});
test.after(async () => { server.close(); await prisma.$disconnect(); });

test("creates and lists a task", async () => {
  const r = await fetch(`${base}/tasks`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ title: "write tests" }) });
  assert.strictEqual(r.status, 201);
  const list = await (await fetch(`${base}/tasks`)).json();
  assert.deepStrictEqual(list.map((t) => t.title), ["write tests"]);
});

test("rejects a task without a title", async () => {
  const r = await fetch(`${base}/tasks`, { method: "POST", headers: { "content-type": "application/json" }, body: "{}" });
  assert.strictEqual(r.status, 400);
});
