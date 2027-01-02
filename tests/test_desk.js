/* Exercise the shipped component against WebSocket responses. No browser or hardware needed. */
"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");

const path = join(__dirname, "../custom_components/open_hvac/desk/desk.js");
let Desk;
runInNewContext(readFileSync(path, "utf8"), {
  customElements: { get() {}, define(name, cls) { Desk = cls; } },
  HTMLElement: class {
    attachShadow() {
      const nodes = new Map();
      this.shadowRoot = {
        querySelectorAll: () => [],
        getElementById(id) {
          if (!nodes.has(id)) nodes.set(id, {
            value: "", classList: {toggle() {}},
            replaceChildren() { this.innerHTML = ""; },
            close() { this.open = false; },
            showModal() { this.open = true; },
          });
          return nodes.get(id);
        },
      };
    }
  },
  setTimeout, clearTimeout,
}, {filename: path});

const start = 1800000000000;
const point = (value, offset=0, extra={}) => ({
  key: "supply", name: "Supply", unit: "°C", value, observed_ms: start + offset,
  interval_s: 30, ...extra,
});
const device = (points, extra={}) => ({
  id: "a", title: "Test site", profile: "eh800", model: "Ouman",
  state: "online", access: "enabled", points, history: [], ...extra,
});

async function refresh(desk, ...devices) {
  desk.hass = {callWS: async () => devices};
  await desk.update();
  assert.equal(desk.lost, false);
}

test("only HA observations enter the view, baseline and report", async () => {
  const desk = new Desk();
  await refresh(desk,
    device([point(88)], {id: "b", simulated: true}),
    device([point(77)], {id: "c", state: "saved"}),
    device([point(0, 0, {samples: [{v: 42, t: 1}], before: 12})]));
  assert.equal(desk.devices.length, 1);
  assert.equal(desk.base.size, 0);
  assert.equal(desk.traces.get("a").get("supply").length, 1);
  assert.match(desk.$("plot").innerHTML, /<strong>0 °C<\/strong>/);
  assert.doesNotMatch(desk.$("table").innerHTML, /12 °C|77 °C|88 °C/);
  desk.capture();
  await refresh(desk, device([point(-1.5, 30000)]));
  assert.match(desk.$("table").innerHTML, /0 °C.*-1.5 °C/s);
  desk.reviewReport();
  assert.match(desk.$("paper").srcdoc, /1 changed of 1 comparable/);
  assert.doesNotMatch(desk.$("paper").srcdoc, /Test site|-1.5 °C/);
});

test("cached reads do not pad trends, every genuinely new poll counts even at zero", async () => {
  const desk = new Desk();
  const read = offset => refresh(desk, device([
    point(0, offset), point(32, offset<300000 ? 0 : offset, {key:"setting_69", interval_s:300}),
  ]));
  await read(0);
  await read(0);
  await read(30000);
  const traces = desk.traces.get("a");
  assert.equal(traces.get("supply").length, 2);
  assert.equal(traces.get("setting_69").length, 1);
  await read(300000);
  assert.equal(traces.get("supply")[1].gapAfter, true);
  assert.equal(traces.get("setting_69").length, 2);
  assert.ok(!traces.get("setting_69")[0].gapAfter);
  assert.match(desk.$("plot").innerHTML, /3 readings/);
});

test("absent or invalid observations never become current values or active controls", async () => {
  const desk = new Desk();
  for (const extra of [{observed_ms:null}, {observed_ms:NaN}, {simulated:true}, {value:NaN}, {value:null}]) {
    const p = point(31, 0, {control:{}, alert:true, ...extra});
    await refresh(desk, device([p]));
    assert.equal(desk.current.points[0].value, null);
    assert.equal(desk.current.points[0].alert, false);
    assert.match(desk.$("table").innerHTML, /disabled>Edit/);
    assert.doesNotMatch(desk.$("plot").innerHTML, /31 °C/);
  }
  assert.equal(desk.traces.get("a").size, 0);
  await refresh(desk, device([point(false, 0, {unit:null})]));
  assert.match(desk.$("table").innerHTML, /<b>Off<\/b>/);
});

test("failed poll interrupts the line, closes the editor and does not add a reading", async () => {
  const desk = new Desk();
  const poll = (state, offset) => refresh(desk, device([point(27, offset, {control:{}})], {state}));
  await poll("online", 0);
  desk.editing = {id:"a", key:"supply", value:27, title:"Test site"};
  desk.$("dialog").open = true;
  await poll("failed", 0);
  assert.equal(desk.$("dialog").open, false);
  assert.doesNotMatch(desk.$("table").innerHTML, /27 °C/);
  assert.match(desk.$("table").innerHTML, /disabled>Edit/);
  await poll("online", 60000);
  const samples = desk.traces.get("a").get("supply");
  assert.equal(samples.length, 2);
  assert.equal(samples[0].gapAfter, true);
  assert.equal(desk.$("plot").innerHTML.match(/<circle /g).length, 2);
});

test("lost connection clears live data and prevents reviewing an old report", async () => {
  const desk = new Desk();
  await refresh(desk, device([point(27)]));
  desk.reviewReport();
  desk.hass = {callWS: async () => { throw new Error("offline"); }};
  await desk.update();
  assert.equal(desk.lost, true);
  assert.equal(desk.current, undefined);
  assert.equal(desk.$("table").innerHTML, "");
  assert.equal(desk.$("plot").innerHTML, "");
  assert.equal(desk.$("review").open, false);
  assert.equal(desk.$("report").disabled, true);
  assert.equal(desk.$("baseline").disabled, true);
  assert.equal(desk.traces.size, 0);
});
