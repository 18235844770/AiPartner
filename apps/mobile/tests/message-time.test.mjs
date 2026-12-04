import assert from "node:assert/strict";
import test from "node:test";

import { messageTimeLabel } from "../src/domain/message-time.ts";

const today = new Date(2026, 11, 4, 12);
const timestamp = (day, hour, minute, second = 0) => new Date(2026, 11, day, hour, minute, second).toISOString();

test("shows the first message and starts a new group at five minutes", () => {
  const current = timestamp(4, 9, 48);
  assert.equal(messageTimeLabel(current, undefined, today), "09:48");
  assert.equal(messageTimeLabel(current, timestamp(4, 9, 43, 1), today), "");
  assert.equal(messageTimeLabel(current, timestamp(4, 9, 43), today), "09:48");
  assert.equal(messageTimeLabel(current, timestamp(4, 9, 42), today), "09:48");
});

test("uses the local calendar date and keeps the same gap rule across midnight", () => {
  assert.equal(messageTimeLabel(timestamp(3, 16, 20), undefined, today), "2026年12月3日 16:20");
  assert.equal(messageTimeLabel(timestamp(4, 0, 1), timestamp(3, 23, 59), today), "");
  assert.equal(messageTimeLabel(timestamp(4, 0, 5), timestamp(3, 23, 59), today), "00:05");
});
