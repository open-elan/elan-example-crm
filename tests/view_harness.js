// Draw one crm-views view in Node, with no browser: a fake DOM, the host's
// postMessage replaced by a recorder. Reads {mode, script, result} as JSON on
// stdin and prints {text, buttons, messages, errors} as JSON on stdout:
//
//   text      every textContent drawn, in document order
//   buttons   what each clickable element sends into the chat when clicked
//   messages  every message the view posted to the host (initialize, size...)
//
// Used by tests/test_view_rendering.py; needs nothing but node.
"use strict";

function makeNode(tag) {
  return {
    tagName: tag, className: "", childNodes: [], style: {}, listeners: {}, value: "",
    _text: "",
    set textContent(v) { this._text = String(v); this.childNodes = []; },
    get textContent() { return this._text + this.childNodes.map(function (c) { return c.textContent; }).join(" "); },
    appendChild: function (c) { this.childNodes.push(c); return c; },
    addEventListener: function (type, fn) { this.listeners[type] = fn; },
  };
}

function walk(node, out) {
  if (node._text) out.text.push(node._text);
  if (node.listeners.click) out.clickable.push(node);
  if (node.listeners.change) out.selects.push(node);
  node.childNodes.forEach(function (c) { walk(c, out); });
}

let input = "";
process.stdin.on("data", function (d) { input += d; });
process.stdin.on("end", function () {
  const { mode, script, result } = JSON.parse(input);
  const root = makeNode("div");
  const messages = [];
  let onMessage = null;
  const sandbox = {
    document: {
      createElement: makeNode,
      getElementById: function () { return root; },
      documentElement: { scrollHeight: 400 },
    },
    parent: { postMessage: function (m) { messages.push(m); } },
    window: { addEventListener: function (t, fn) { if (t === "message") onMessage = fn; } },
  };
  const errors = [];
  try {
    const run = new Function("document", "parent", "window", script.replace("__MODE__", mode));
    run(sandbox.document, sandbox.parent, sandbox.window);
    onMessage({ data: { jsonrpc: "2.0", method: "ui/notifications/tool-result",
                        params: { structuredContent: result } } });
  } catch (e) {
    errors.push(String(e && e.stack || e));
  }
  const out = { text: [], clickable: [], selects: [] };
  walk(root, out);
  const before = messages.length;
  out.clickable.forEach(function (n) { n.listeners.click(); });
  out.selects.forEach(function (n) { n.value = "WON"; n.listeners.change(); });
  const buttons = messages.slice(before).filter(function (m) { return m.method === "ui/message"; })
    .map(function (m) { return m.params.content.text; });
  process.stdout.write(JSON.stringify({ text: out.text, buttons: buttons,
    messages: messages.slice(0, before).map(function (m) { return m.method; }), errors: errors }));
});
