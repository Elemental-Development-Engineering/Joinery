import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement as el } from "react";
import { renderToStaticMarkup as render } from "react-dom/server";
import * as ui from "./dist/index.js";
test("inert output and accessible form defaults", () => {
  assert.match(render(el(ui.IdentityForm, { setup: true })), /one-time-code/);
  assert.doesNotMatch(
    render(el(ui.TokenWizard, { scopes: ["write"] })),
    /checked/,
  );
  assert.match(render(el(ui.JobStatus, { state: "queued" })), /role="status"/);
  assert.doesNotMatch(
    render(
      el(ui.Provenance, { source: '<img src="https://example.invalid">' }),
    ),
    /<img/,
  );
  assert.doesNotMatch(render(el(ui.Lightbox, { alt: "Photo" })), /src=/);
});

test("consumer upload and review props render without triggering actions", () => {
  const fail = () => assert.fail("render caused a side effect");
  const upload = render(el(ui.ImageUpload, { upload: fail }));
  assert.match(upload, /type="file"/);
  const diff = render(
    el(ui.ReviewDiff, { before: "<old>", after: "<new>", decide: fail }),
  );
  assert.match(diff, /&lt;old&gt;/);
  assert.match(diff, /&lt;new&gt;/);
  assert.match(diff, /Approve/);
  assert.match(diff, /Reject/);
});
