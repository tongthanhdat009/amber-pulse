import assert from "node:assert/strict";
import test from "node:test";
import { toursFor } from "../src/components/guide/tours.ts";

function titles(reply, phone = false) {
  return toursFor({ reply, phone }).chat.steps.map((step) => step.title);
}

test("an empty chat guides users to the Help Center without offering answer actions", () => {
  const steps = titles("empty");
  assert.ok(!steps.includes("Copy an answer"));
  assert.ok(!steps.includes("Check the source"));
  assert.ok(steps.includes("Browse help articles"));
});

test("a reply can be copied, but only a cited reply offers citation inspection", () => {
  assert.ok(titles("plain").includes("Copy an answer"));
  assert.ok(!titles("plain").includes("Check the source"));
  assert.ok(titles("cited").includes("Copy an answer"));
  assert.ok(titles("cited").includes("Check the source"));
});

test("the layout switch is only offered on larger screens", () => {
  assert.ok(!titles("cited", true).includes("Switch the chat layout"));
  assert.ok(titles("cited").includes("Switch the chat layout"));
});
