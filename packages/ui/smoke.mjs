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
