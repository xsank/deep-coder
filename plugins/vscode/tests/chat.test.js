const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { JSDOM } = require("jsdom");

function panel(t) {
  const html = fs.readFileSync("src/chatPanel.ts", "utf8").match(/<body>[\s\S]*<\/body>/)[0];
  const { window } = new JSDOM(html, {runScripts:"outside-only"});
  t.after(() => window.close());
  const sent = [];
  window.acquireVsCodeApi = () => ({ postMessage: msg => sent.push(JSON.parse(JSON.stringify(msg))) });
  window.eval(fs.readFileSync("media/chat.js", "utf8"));
  assert.deepEqual(sent.pop(), {type:"ready"});
  return {
    sent, window,
    find: selector => window.document.querySelector(selector),
    receive: data => window.dispatchEvent(new window.MessageEvent("message", {data})),
  };
}

test("IME composition does not submit a half-written prompt", t => {
  const {sent, window, find} = panel(t);
  const input = find("#input");
  input.value = "请修复";
  for (const isComposing of [true, false]) {
    input.dispatchEvent(new window.KeyboardEvent("keydown", {key:"Enter", isComposing}));
    assert.equal(sent.length, isComposing ? 0 : 1);
  }
  assert.deepEqual(sent[0], {type:"chat", message:"请修复"});
  find("#cancel-btn").click();
  assert.equal(sent[1].type, "cancel");
});

test("plan approval and tool rejection return their original ids", t => {
  const {sent, find, receive} = panel(t);
  receive({type:"plan_approval", id:"a", description:"任务", tasks:[{id:"B", desc:"修改", deps:["A"]}]});
  assert.match(find(".args").textContent, /依赖 A/);
  find(".approve-btn").click();
  assert.deepEqual(sent.pop(), {type:"plan_approval_response", id:"a", decision:"yes"});
  receive({type:"approval", id:"b", tool:"exec_shell", arguments:'{"command":"echo 1"}'});
  find(".deny-btn").click();
  assert.deepEqual(sent.pop(), {type:"approval_response", id:"b", approved:false});
  receive({type:"approval", id:"c", tool:"write_file", arguments:"{}"});
  receive({type:"connection", status:"disconnected"});
  assert.ok(find(".approve-btn").disabled);
  assert.equal(find("#send-btn").style.display, "");
});

test("diff, status and reports remain text, including during streaming", t => {
  const {find, receive} = panel(t);
  const raw = '<img src=x onerror="alert(1)">';
  receive({type:"task_progress", task_id:raw, status:"running", detail:raw});
  receive({type:"diff", file:raw, patch:"@@ -51 +51 @@\n+" + raw});
  assert.equal(find(".added").textContent, "+" + raw);
  receive({type:"token", content:"**完成** " + raw});
  receive({type:"cost", cost:0.123});
  receive({type:"done"});
  assert.equal(find("strong").textContent, "完成");
  assert.equal(find("img"), null);
  assert.match(find("#cost-text").textContent, /¥0.123000/);
});

test("direct OCR output preserves source text without interpreting markup", t => {
  const {find, receive} = panel(t);
  const text = "**build**\n<img src=x>\n  return 1;";
  receive({type:"done", content:text, plain:true});
  assert.equal(find(".content").textContent, text);
  assert.equal(find(".content").style.whiteSpace, "pre-wrap");
  assert.equal(find("img"), null);
  assert.equal(find("strong"), null);
});

test("routing mode stays a slash command, with the full route available on hover", t => {
  const {sent, window, find, receive} = panel(t);
  const input = find("#input");
  input.value = "/mode auto";
  input.dispatchEvent(new window.KeyboardEvent("keydown", {key:"Enter"}));
  assert.deepEqual(sent.pop(), {type:"command", command:"/mode auto"});
  receive({type:"done", content:"当前模式 auto", mode:"auto"});
  assert.match(find("#status-text").textContent, /auto/);
  receive({type:"plan_approval", id:"A", description:"修改", tasks:[], route:"本地规划"});
  assert.match(find(".args").textContent, /本地规划/);
  const route = "auto · 本地规划 → Flash 执行 → Pro 复核";
  receive({type:"cost", cost:0.001, route});
  assert.equal(find("#status-text").title, route);
  receive({type:"connection", status:"disconnected"});
  assert.equal(find("#status-text").title, "");
});
