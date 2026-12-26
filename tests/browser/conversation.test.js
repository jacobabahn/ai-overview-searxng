import assert from "node:assert/strict";
import {test} from "node:test";
import {Conversation} from "../../src/ai_overview/static/conversation.js";

const tick = () => new Promise(resolve => setImmediate(resolve));
function harness(picker = true, client) {
  const calls = [];
  const events = [];
  const conversation = new Conversation({
    token: "original-search",
    client,
    selected: {profile: "go", model: "first"},
    endpoints: {stream: "/stream", ...(picker ? {models: "/models", select: "/select"} : {})},
    onEvent: (event, state) => events.push({event, state}),
    fetch: (url, options) => new Promise((resolve, reject) => {
      calls.push({url, body: JSON.parse(options.body), signal: options.signal, resolve, reject});
    }),
  });
  return {conversation, calls, events};
}
function sse(...events) {
  return new Response(events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
    {headers: {"Content-Type": "text/event-stream"}});
}
const done = token => sse(["text_delta", {text: "Answer [1]"}], ["done", {token, can_follow_up: true}]);
const json = (data, status = 200) => new Response(JSON.stringify(data), {status, headers: {"Content-Type": "application/json"}});
async function nextCall(calls, count) {
  for (let i = 0; i < 10 && calls.length < count; i++) await tick();
  assert.equal(calls.length, count);
  return calls[count - 1];
}

test("buffered text renders once per read, before status changes and stream errors", async () => {
  const {conversation: c, calls, events} = harness(false);
  let stream;
  const body = new ReadableStream({start(controller) { stream = controller; }});
  const work = c.run();
  calls[0].resolve(new Response(body, {headers: {"Content-Type": "text/event-stream"}}));
  const send = text => stream.enqueue(new TextEncoder().encode(text));
  const delta = text => `event: text_delta\ndata: ${JSON.stringify({text})}\n\n`;
  const received = () => events.map(e => e.event)
    .filter(e => ["text_delta", "status", "turn_error"].includes(e.name))
    .map(e => e.data.text ?? e.data.message);
  send(delta("The ") + delta("sky") + "event: text_delta\nda");
  await tick();
  assert.deepEqual(received(), ["The sky"]);
  send('ta: {"text":" is"}\n\nevent: status\ndata: {"message":"Writing"}\n\n' +
    delta(" blue") + delta(".") + "event: error\ndata: {\"message\":\"Interrupted\"}\n\n");
  await work;
  assert.deepEqual(received(), ["The sky", " is", "Writing", " blue.", "Interrupted"]);
});

test("a malformed event keeps earlier text from the same read", async () => {
  const {conversation: c, calls, events} = harness(false);
  const work = c.run();
  calls[0].resolve(new Response('event: text_delta\ndata: {"text":"Partial"}\n\nevent: text_delta\ndata: {\n\n',
    {headers: {"Content-Type": "text/event-stream"}}));
  await work;
  assert.equal(events.find(e => e.event.name === "text_delta").event.data.text, "Partial");
  assert.equal(c.state.canRetry, true);
});

test("model selection reserves the conversation against Retry and other actions", async () => {
  const {conversation: c, calls, events} = harness();
  const first = c.run();
  calls[0].resolve(sse(["error", {message: "Failed"}]));
  await first;
  assert.equal(c.state.canRetry, true);
  const switching = c.restart({profile: "go", model: "second"});
  assert.equal(c.state.phase, "selecting");
  await Promise.all([c.retry(), c.run("follow-up"), c.restart()]);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].url, "/select");
  assert.equal(calls[1].body.token, "original-search");
  calls[1].resolve(json({token: "selected-search"}));
  const generation = await nextCall(calls, 3);
  assert.equal(generation.body.token, "selected-search");
  generation.resolve(done("second-continuation"));
  await switching;
  const followup = c.run("Why?");
  assert.deepEqual(calls[3].body, {token: "second-continuation", question: "Why?"});
  calls[3].resolve(done("next-continuation"));
  await followup;
  assert.equal(events.filter(e => e.event.name === "reset").length, 1);
});

test("failed selection preserves the previous continuation and retry question", async () => {
  const {conversation: c, calls, events} = harness();
  let work = c.run(); calls[0].resolve(done("first-continuation")); await work;
  work = c.run("Why?"); calls[1].resolve(sse(["error", {message: "Failed"}])); await work;
  work = c.restart({profile: "go", model: "second"});
  calls[2].resolve(json({message: "Unavailable"}, 503));
  await assert.rejects(work, /Unavailable/);
  assert.equal(c.state.selected.model, "first");
  assert.equal(c.state.canFollowUp, true);
  assert.equal(c.state.canRetry, true);
  assert.equal(events.some(e => e.event.name === "reset"), false);
  work = c.retry();
  assert.deepEqual(calls[3].body, {token: "first-continuation", question: "Why?"});
  calls[3].resolve(done("retry-continuation")); await work;
});

test("Stop rejects a late done and retries with the last successful token", async () => {
  const {conversation: c, calls, events} = harness(false);
  let work = c.run(); calls[0].resolve(done("first-continuation")); await work;
  let streamController;
  let cancelled = false;
  const body = new ReadableStream({start(controller) { streamController = controller; }, cancel() { cancelled = true; }});
  work = c.run("Why?");
  calls[1].resolve(new Response(body, {headers: {"Content-Type": "text/event-stream"}}));
  await tick();
  c.stop();
  assert.equal(calls[1].signal.aborted, true);
  streamController.enqueue(new TextEncoder().encode('event: done\ndata: {"token":"late-token","can_follow_up":true}\n\n'));
  await work;
  assert.equal(cancelled, true);
  assert.match(events.findLast(e => e.event.name === "turn_error").event.data.message, /Stopped/);
  assert.equal(events.findLast(e => e.event.name === "turn_error").event.data.stopped, true);
  work = c.retry();
  assert.deepEqual(calls[2].body, {token: "first-continuation", question: "Why?"});
  calls[2].resolve(done("retry-continuation")); await work;
});

test("configured model starts while model discovery is pending", async () => {
  const {conversation: c, calls} = harness();
  const work = c.start();
  assert.equal(calls[0].url, "/stream");
  const catalog = await nextCall(calls, 2);
  assert.equal(catalog.url, "/models");
  calls[0].resolve(done("continuation")); await work;
  assert.equal(c.state.loadingModels, true);
  catalog.resolve(json({choices: [], warnings: []})); await tick();
  assert.equal(c.state.loadingModels, false);
});

test("saved model is selected before initial generation, with no overlapping start", async () => {
  const {conversation: c, calls} = harness();
  const choice = {profile: "go", model: "second"};
  const work = c.start(choice);
  const catalog = await nextCall(calls, 1);
  assert.equal(catalog.url, "/models");
  await c.run(); assert.equal(calls.length, 1);
  catalog.resolve(json({choices: [choice], warnings: []}));
  const selection = await nextCall(calls, 2);
  assert.equal(selection.url, "/select"); selection.resolve(json({token: "selected"}));
  const stream = await nextCall(calls, 3);
  assert.equal(stream.body.token, "selected"); stream.resolve(done("continuation"));
  await work;
});

test("without a picker, restart uses the original search and clears follow-up state", async () => {
  const {conversation: c, calls, events} = harness(false);
  let work = c.start(); calls[0].resolve(done("continuation")); await work;
  work = c.restart();
  assert.deepEqual(calls[1].body, {token: "original-search"});
  assert.equal(c.state.canFollowUp, false);
  calls[1].resolve(done("regenerated")); await work;
  assert.equal(events.filter(e => e.event.name === "reset").length, 1);
});

test("premature EOF does not advance the continuation", async () => {
  const {conversation: c, calls} = harness(false);
  let work = c.run(); calls[0].resolve(done("continuation")); await work;
  work = c.run("Why?"); calls[1].resolve(sse(["text_delta", {text: "Partial"}])); await work;
  assert.equal(c.state.canRetry, true);
  work = c.retry(); assert.equal(calls[2].body.token, "continuation");
  calls[2].resolve(done("retry")); await work;
});

test("aborting selection cannot reset the displayed conversation or commit its token", async () => {
  const {conversation: c, calls, events} = harness();
  let work = c.run(); calls[0].resolve(done("continuation")); await work;
  work = c.restart({profile: "go", model: "second"});
  c.stop(); calls[1].resolve(json({token: "late-selection"}));
  await assert.rejects(work, {name: "AbortError"});
  assert.equal(c.state.selected.model, "first");
  assert.equal(events.some(e => e.event.name === "reset"), false);
  work = c.run("Why?"); assert.equal(calls[2].body.token, "continuation");
  calls[2].resolve(done("next")); await work;
});

const busy = () => new Response('event: error\ndata: {"code":"busy","message":"Busy"}\n\n',
  {status: 429, headers: {"Content-Type": "text/event-stream"}});

test("busy admission retries the same turn and reserves the conversation while waiting", async t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  const {conversation: c, calls, events} = harness(false);
  let work = c.run(); calls[0].resolve(done("continuation")); await work;
  work = c.run("Why?"); calls[1].resolve(busy()); await tick();
  assert.equal(c.state.phase, "waiting");
  assert.equal(c.state.busy, true);
  assert.equal(c.state.canRetry, false);
  await Promise.all([c.retry(), c.restart(), c.run("Other")]);
  assert.equal(calls.length, 2);
  t.mock.timers.tick(1999); await tick(); assert.equal(calls.length, 2);
  t.mock.timers.tick(1);
  const retry = await nextCall(calls, 3);
  assert.deepEqual(retry.body, {token: "continuation", question: "Why?"});
  retry.resolve(done("next")); await work;
  assert.equal(c.state.busy, false);
  assert.equal(c.state.canRetry, false);
  assert.equal(events.filter(e => e.event.name === "turn_start").length, 2);
  assert.equal(events.filter(e => e.event.name === "turn_error").length, 0);
  assert.deepEqual(events.find(e => e.event.name === "waiting").event.data,
    {attempt: 1, maxAttempts: 3, delay: 2000});
});

test("busy retries back off three times then stop, with manual retry starting a fresh budget", async t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  const {conversation: c, calls, events} = harness(false);
  let work = c.run(); calls[0].resolve(busy()); await tick();
  for (const [index, delay] of [2000, 4000, 8000].entries()) {
    assert.equal(c.state.phase, "waiting");
    t.mock.timers.tick(delay);
    const request = await nextCall(calls, index + 2);
    request.resolve(busy()); await tick();
  }
  await work;
  assert.equal(c.state.busy, false);
  assert.equal(c.state.canRetry, true);
  assert.match(events.findLast(e => e.event.name === "turn_error").event.data.message, /still busy/);
  assert.equal(events.findLast(e => e.event.name === "turn_error").event.data.stopped, false);
  t.mock.timers.tick(60000); await tick(); assert.equal(calls.length, 4);
  work = c.retry(); calls[4].resolve(busy()); await tick();
  assert.equal(events.findLast(e => e.event.name === "waiting").event.data.attempt, 1);
  t.mock.timers.tick(2000);
  const request = await nextCall(calls, 6); request.resolve(done("next")); await work;
});

test("canceling a busy wait immediately releases it and cancels every scheduled request", async t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  const {conversation: c, calls, events} = harness(false);
  const work = c.run(); calls[0].resolve(busy()); await tick();
  c.stop(); await work;
  assert.equal(c.state.busy, false);
  assert.equal(c.state.canRetry, true);
  assert.match(events.findLast(e => e.event.name === "turn_error").event.data.message, /Waiting canceled/);
  t.mock.timers.tick(60000); await tick(); assert.equal(calls.length, 1);
});

test("provider limits, other HTTP failures, and partial answers never auto-retry", async t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  for (const response of [
    new Response('event: error\ndata: {"code":"provider_limit","message":"Usage limit"}\n\n',
      {status: 429, headers: {"Content-Type": "text/event-stream"}}),
    sse(["error", {code: "busy", message: "Upstream busy"}]),
    new Response('event: text_delta\ndata: {"text":"Partial"}\n\nevent: error\ndata: {"code":"busy","message":"Busy"}\n\n',
      {status: 429, headers: {"Content-Type": "text/event-stream"}}),
    new Response("Unavailable", {status: 503}),
  ]) {
    const {conversation: c, calls, events} = harness(false);
    const work = c.run(); calls[0].resolve(response); await work;
    assert.equal(c.state.canRetry, true);
    assert.equal(events.some(e => e.event.name === "waiting"), false);
    t.mock.timers.tick(60000); await tick(); assert.equal(calls.length, 1);
  }
});

test("a reached request limit is a notice with nothing to retry", async t => {
  t.mock.timers.enable({apis: ["setTimeout"]});
  const {conversation: c, calls, events} = harness(false);
  let work = c.run(); calls[0].resolve(done("continuation")); await work;
  work = c.run("Why?");
  calls[1].resolve(sse(["error", {code: "rate_limited", message: "Try again in about 40 minutes."}]));
  await work;
  const error = events.findLast(e => e.event.name === "turn_error");
  assert.deepEqual(error.event.data, {code: "rate_limited", stopped: false, message: "Try again in about 40 minutes."});
  assert.equal(c.state.canRetry, false);
  assert.equal(c.state.canFollowUp, true);
  await c.retry();
  assert.equal(events.some(e => e.event.name === "waiting"), false);
  t.mock.timers.tick(60000); await tick(); assert.equal(calls.length, 2);
  // The reader can still ask again later, from the same continuation.
  work = c.run("Why?"); assert.equal(calls[2].body.token, "continuation");
  calls[2].resolve(done("next")); await work;
});

test("the browser cache ID is sent with requests, and Regenerate asks for a fresh answer", async () => {
  const {conversation: c, calls} = harness(false, "browser-id");
  let work = c.start(); calls[0].resolve(done("continuation")); await work;
  assert.deepEqual(calls[0].body, {token: "original-search", client: "browser-id"});
  work = c.run("Why?"); calls[1].resolve(done("next")); await work;
  assert.deepEqual(calls[1].body, {token: "continuation", question: "Why?", client: "browser-id"});
  work = c.restart(undefined, {fresh: true}); calls[2].resolve(done("regenerated")); await work;
  assert.deepEqual(calls[2].body, {token: "original-search", client: "browser-id", fresh: true});
  work = c.retry(); await work;
  assert.equal(calls.length, 3);
});

test("suggestions use the latest continuation and go stale with it", async () => {
  const calls = [];
  const conversation = new Conversation({
    token: "original-search",
    selected: {profile: "go", model: "first"},
    endpoints: {stream: "/stream", suggest: "/suggest"},
    onEvent: () => {},
    fetch: (url, options) => new Promise(resolve => calls.push({url, body: JSON.parse(options.body), resolve})),
  });
  assert.deepEqual(await conversation.suggest(), []);
  assert.equal(calls.length, 0);
  const run = conversation.start();
  (await nextCall(calls, 1)).resolve(done("first-continuation"));
  await run;
  const pending = conversation.suggest();
  const request = await nextCall(calls, 2);
  assert.deepEqual(request.body, {token: "first-continuation"});
  request.resolve(json({questions: ["Why?", 7, " ", "How?", "When?", "Where?"]}));
  assert.deepEqual(await pending, ["Why?", "How?", "When?"]);
  const stale = conversation.suggest();
  const second = await nextCall(calls, 3);
  const followUp = conversation.run("Next?");
  second.resolve(json({questions: ["Old?"]}));
  assert.deepEqual(await stale, []);
  (await nextCall(calls, 4)).resolve(done("second-continuation"));
  await followUp;
});

test("suggestions sent with an answer are used without another request", async () => {
  const calls = [];
  const events = [];
  let chatting = false;
  const conversation = new Conversation({
    token: "original-search",
    selected: {profile: "go", model: "first"},
    endpoints: {stream: "/stream", suggest: "/suggest"},
    onEvent: event => events.push(event.name),
    wantsSuggestions: () => chatting,
    fetch: (url, options) => new Promise(resolve => calls.push({url, body: JSON.parse(options.body), resolve})),
  });
  const run = conversation.start();
  const first = await nextCall(calls, 1);
  // Only asked for while chatting.
  assert.deepEqual(first.body, {token: "original-search"});
  first.resolve(done("first-continuation"));
  await run;
  chatting = true;
  const followUp = conversation.run("Next?");
  const second = await nextCall(calls, 2);
  assert.deepEqual(second.body, {token: "first-continuation", question: "Next?", suggest: true});
  second.resolve(sse(
    ["text_delta", {text: "Answer [1]"}],
    ["suggestions", {questions: ["Why?", 7, "How?"]}],
    ["done", {token: "second-continuation", can_follow_up: true}],
  ));
  await followUp;
  assert.ok(!events.includes("suggestions"));
  assert.deepEqual(await conversation.suggest(), ["Why?", "How?"]);
  assert.equal(calls.length, 2);
  // The next answer starts without them: no event means the client asks afterwards.
  const third = conversation.run("Again?");
  (await nextCall(calls, 3)).resolve(done("third-continuation"));
  await third;
  const pending = conversation.suggest();
  (await nextCall(calls, 4)).resolve(json({questions: ["Later?"]}));
  assert.deepEqual(await pending, ["Later?"]);
});

test("suggestions can follow a finished answer on its stream", async () => {
  const calls = [];
  const conversation = new Conversation({
    token: "original-search",
    selected: {profile: "go", model: "first"},
    endpoints: {stream: "/stream", suggest: "/suggest"},
    onEvent: () => {},
    wantsSuggestions: () => true,
    fetch: (url, options) => new Promise(resolve => calls.push({url, body: JSON.parse(options.body), resolve})),
  });
  const encoder = new TextEncoder();
  const frame = (name, data) => encoder.encode(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);
  let later;
  const body = new ReadableStream({start(controller) {
    controller.enqueue(frame("text_delta", {text: "Answer [1]"}));
    controller.enqueue(frame("done", {token: "first-continuation", can_follow_up: true, suggesting: true}));
    later = controller;
  }});
  const run = conversation.start();
  (await nextCall(calls, 1)).resolve(new Response(body, {headers: {"Content-Type": "text/event-stream"}}));
  // The answer is done while its suggestions are still on their way.
  await run;
  assert.equal(conversation.state.busy, false);
  assert.equal(conversation.state.canFollowUp, true);
  const pending = conversation.suggest();
  later.enqueue(frame("suggestions", {questions: ["Why?"]}));
  later.close();
  assert.deepEqual(await pending, ["Why?"]);
  assert.equal(calls.length, 1);

  // A newer turn stops listening; its own suggestions come from a request.
  const second = new ReadableStream({start(controller) {
    controller.enqueue(frame("text_delta", {text: "Answer [1]"}));
    controller.enqueue(frame("done", {token: "second-continuation", can_follow_up: true, suggesting: true}));
  }});
  const followUp = conversation.run("Next?");
  (await nextCall(calls, 2)).resolve(new Response(second, {headers: {"Content-Type": "text/event-stream"}}));
  await followUp;
  const stale = conversation.suggest();
  const third = conversation.run("Again?");
  assert.deepEqual(await stale, []);
  (await nextCall(calls, 3)).resolve(done("third-continuation"));
  await third;
});

test("suggestions started mid-answer are waited for instead of asked again", async () => {
  const calls = [];
  let chatting = false;
  const conversation = new Conversation({
    token: "original-search",
    selected: {profile: "go", model: "first"},
    endpoints: {stream: "/stream", suggest: "/suggest"},
    onEvent: () => {},
    wantsSuggestions: () => chatting,
    fetch: (url, options) => new Promise(resolve => calls.push({url, body: JSON.parse(options.body), resolve})),
  });
  conversation.suggestAhead();
  assert.equal(calls.length, 0);
  const run = conversation.start();
  const stream = await nextCall(calls, 1);
  // Chat entered while the first answer streams: ask now, from the search itself.
  chatting = true;
  conversation.suggestAhead();
  conversation.suggestAhead();
  const ahead = await nextCall(calls, 2);
  assert.deepEqual([ahead.url, ahead.body], ["/suggest", {token: "original-search"}]);
  stream.resolve(done("first-continuation"));
  await run;
  const pending = conversation.suggest();
  ahead.resolve(json({questions: ["Why?"]}));
  assert.deepEqual(await pending, ["Why?"]);
  assert.equal(calls.length, 2);
  // A stream that brings its own suggestions, or a follow-up, starts none here.
  const followUp = conversation.run("Next?");
  await nextCall(calls, 3);
  conversation.suggestAhead();
  await tick();
  assert.equal(calls.length, 3);
  calls[2].resolve(done("second-continuation"));
  await followUp;
});

test("a remembered thinking level is selected, or dropped when the model no longer offers it", async () => {
  const models = json({choices: [{profile: "go", model: "first", protocol: "chat", thinking_levels: ["off", "low"]}], warnings: []});
  for (const [saved, sent] of [["low", "low"], ["high", undefined]]) {
    const {conversation: c, calls} = harness();
    const run = c.start({profile: "go", model: "first", thinking: saved});
    (await nextCall(calls, 1)).resolve(models.clone());
    const select = await nextCall(calls, 2);
    assert.equal(select.url, "/select");
    assert.equal(select.body.thinking, sent);
    select.resolve(json({token: "selected"}));
    (await nextCall(calls, 3)).resolve(done("first-continuation"));
    await run;
    assert.equal(c.state.selected.thinking, sent ?? null);
  }
  // Nothing remembered beyond the default: no selection request.
  const {conversation: c, calls} = harness();
  const run = c.start({profile: "go", model: "first", thinking: null});
  await nextCall(calls, 2);
  assert.deepEqual(calls.map(call => call.url).sort(), ["/models", "/stream"]);
  calls.find(call => call.url === "/models").resolve(models.clone());
  calls.find(call => call.url === "/stream").resolve(done("first-continuation"));
  await run;
});
