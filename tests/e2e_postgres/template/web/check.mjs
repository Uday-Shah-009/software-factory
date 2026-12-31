import assert from "node:assert";
import { render } from "./app.js";
assert.strictEqual(render([{ title: "a" }]), "<li>a</li>");
console.log("web ok");
