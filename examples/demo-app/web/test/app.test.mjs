import { test } from "node:test";
import assert from "node:assert/strict";
import { renderItem, renderList } from "../app.mjs";

test("renders an item", () => assert.equal(renderItem({ title: "a", done: false }), "[ ] a"));
test("renders a done item", () => assert.equal(renderItem({ title: "a", done: true }), "[x] a"));
test("empty list", () => assert.equal(renderList([]), "Nothing to do"));
