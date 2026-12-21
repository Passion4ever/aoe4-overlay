// node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import "../src/remote-data.js";
import { buildData, BASELINE_FLAGS } from "../scripts/build-data.mjs";

const { RemoteData } = globalThis;
const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

// 1x1 透明 PNG
const PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==";
const PNG_URL = "data:image/png;base64," + PNG_B64;

const good = () => ({
  schema: 1,
  rev: "abc123",
  civs: {
    english: { color: "#C3D1DF", flag: "english", cn: "英格兰", en: "English" },
    new_civ: { color: "#112233", flag: "new_civ", cn: "", en: "New Civ" },
  },
  maps: { Altai: "阿尔泰", Basin: "" },
  flags: { new_civ: PNG_URL },
});

const b64 = (s) => Buffer.from(s, "utf8").toString("base64");
const jsonResponse = (obj, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => obj, text: async () => JSON.stringify(obj) });
const giteeResponse = (doc) => jsonResponse({ type: "file", encoding: "base64", content: b64(JSON.stringify(doc)) });
const SRC = [{ kind: "gitee", url: "g" }, { kind: "raw", url: "r" }];

test("validate：合格数据通过，且只保留已知字段", () => {
  const doc = good();
  doc.civs.english.evil = "<script>";
  doc.extra = 1;
  const res = RemoteData.validate(doc);
  assert.equal(res.ok, true);
  assert.deepEqual(Object.keys(res.data.civs.english).sort(), ["cn", "color", "en", "flag"]);
  assert.equal("extra" in res.data, false);
  assert.equal(res.data.flags.new_civ, PNG_URL);
});

test("validate：允许空的中文名 / 空的地图翻译 / 没有 flags", () => {
  const doc = good();
  delete doc.flags;
  assert.equal(RemoteData.validate(doc).ok, true);
});

const bad = {
  "不是对象(数组，Gitee 找不到文件时就返回 [])": () => [],
  "null": () => null,
  "schema 不对": () => ({ ...good(), schema: 2 }),
  "civs 为空": () => ({ ...good(), civs: {} }),
  "slug 含大写": (d = good()) => ((d.civs.English = d.civs.english), d),
  "slug 含路径符号": (d = good()) => ((d.civs["../x"] = d.civs.english), d),
  "颜色不是 #RRGGBB": (d = good()) => ((d.civs.english.color = "red;background:url(x)"), d),
  "旗帜名带引号(属性注入)": (d = good()) => ((d.civs.english.flag = 'x" onerror="alert(1)'), d),
  "中文名带标签": (d = good()) => ((d.civs.english.cn = "<img src=x>"), d),
  "中文名过长": (d = good()) => ((d.civs.english.cn = "长".repeat(25)), d),
  "英文名不是字符串": (d = good()) => ((d.civs.english.en = 42), d),
  "文明条目是数组": (d = good()) => ((d.civs.english = []), d),
  "地图翻译带标签": (d = good()) => ((d.maps.Altai = "<b>x</b>"), d),
  "地图翻译含控制字符": (d = good()) => ((d.maps.Altai = "a\u0000b"), d),
  "内嵌旗帜是 svg": (d = good()) => ((d.flags.new_civ = "data:image/svg+xml;base64," + PNG_B64), d),
  "内嵌旗帜是 javascript: 地址": (d = good()) => ((d.flags.new_civ = "javascript:alert(1)"), d),
  "内嵌旗帜是外链": (d = good()) => ((d.flags.new_civ = "https://example.com/a.png"), d),
  "内嵌旗帜过大": (d = good()) => ((d.flags.new_civ = "data:image/png;base64," + "A".repeat(300 * 1024)), d),
  "内嵌旗帜名不合法": (d = good()) => ((d.flags["a b"] = PNG_URL), d),
};
for (const [name, make] of Object.entries(bad)) {
  test("validate：拒绝 " + name, () => {
    const res = RemoteData.validate(make());
    assert.equal(res.ok, false);
    assert.equal(typeof res.error, "string");
  });
}

test("merge：远端新增文明；远端空中文名不冲掉内置中文名；内置独有的保留", () => {
  const bundled = {
    civs: {
      english: { color: "#000000", flag: "english", cn: "英格兰", en: "English" },
      rus: { color: "#F74C43", flag: "rus", cn: "罗斯", en: "Rus" },
    },
    maps: { Altai: "阿尔泰", Canal: "运河" },
  };
  const remote = RemoteData.validate({
    ...good(),
    civs: {
      english: { color: "#C3D1DF", flag: "english", cn: "", en: "English" },
      new_civ: { color: "#112233", flag: "new_civ", cn: "", en: "New Civ" },
    },
    maps: { Altai: "", Basin: "", Canal: "大运河" },
  }).data;
  const m = RemoteData.merge(bundled, remote);
  assert.equal(m.civs.english.cn, "英格兰"); // 没被空串冲掉
  assert.equal(m.civs.english.color, "#C3D1DF"); // 其余以远端为准
  assert.equal(m.civs.rus.cn, "罗斯"); // 远端没有 → 保留
  assert.deepEqual(m.civs.new_civ, { color: "#112233", flag: "new_civ", cn: "", en: "New Civ" });
  assert.equal(m.maps.Altai, "阿尔泰");
  assert.equal(m.maps.Canal, "大运河");
  assert.equal(m.maps.Basin, "");
  assert.equal(m.flags.new_civ, PNG_URL);
  assert.equal(bundled.civs.english.color, "#000000"); // 不改动入参
});

test("merge：没有远端数据时原样返回内置数据的副本", () => {
  const bundled = { civs: { rus: { color: "#F74C43", flag: "rus", cn: "罗斯", en: "Rus" } }, maps: { Altai: "阿尔泰" } };
  const m = RemoteData.merge(bundled, null);
  assert.deepEqual(m, { civs: bundled.civs, maps: bundled.maps, flags: {} });
  assert.notEqual(m.civs.rus, bundled.civs.rus);
});

test("fetchRemote：解析 Gitee 的 base64 信封（含中文）", async () => {
  const calls = [];
  const data = await RemoteData.fetchRemote({
    sources: SRC,
    fetchImpl: async (url, init) => { calls.push([url, init]); return giteeResponse(good()); },
  });
  assert.equal(data.civs.english.cn, "英格兰");
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1].credentials, "omit");
  assert.equal(calls[0][1].referrerPolicy, "no-referrer");
});

test("fetchRemote：第一个源失败 / 返回 [] / 数据不合格时换下一个源", async () => {
  for (const first of [
    async () => { throw new Error("网络不通"); },
    async () => jsonResponse([]),
    async () => jsonResponse({}, 500),
    async () => giteeResponse({ ...good(), schema: 99 }),
    async () => jsonResponse({ encoding: "base64", content: "@@@不是base64@@@" }),
  ]) {
    const data = await RemoteData.fetchRemote({
      sources: SRC,
      fetchImpl: async (url) => (url === "g" ? first() : { ok: true, status: 200, text: async () => JSON.stringify(good()) }),
    });
    assert.equal(data.civs.new_civ.en, "New Civ");
  }
});

test("fetchRemote：全部失败时抛错，并说明每个源的原因", async () => {
  await assert.rejects(
    RemoteData.fetchRemote({ sources: SRC, fetchImpl: async () => jsonResponse({}, 503) }),
    /gitee: HTTP 503.*raw: HTTP 503/
  );
});

test("fetchRemote：超时会中止请求", async () => {
  const hang = (url, init) => new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(new Error("aborted"))));
  await assert.rejects(RemoteData.fetchRemote({ sources: SRC, fetchImpl: hang, timeoutMs: 30 }), /全部获取失败/);
});

test("缓存：存取往返；损坏或不合格的缓存被忽略", () => {
  const store = new Map();
  const storage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v) };
  assert.equal(RemoteData.loadCache(storage), null);
  const data = RemoteData.validate(good()).data;
  assert.equal(RemoteData.saveCache(storage, data), true);
  assert.deepEqual(RemoteData.loadCache(storage), data);
  store.set(RemoteData.CACHE_KEY, "{不是 json");
  assert.equal(RemoteData.loadCache(storage), null);
  store.set(RemoteData.CACHE_KEY, JSON.stringify({ data: { ...good(), schema: 7 } }));
  assert.equal(RemoteData.loadCache(storage), null);
  assert.equal(RemoteData.saveCache({ setItem() { throw new Error("quota"); } }, data), false);
});

test("打包：仓库现有数据能生成、通过客户端校验，且输出稳定", async () => {
  const dataJsText = await readFile(join(ROOT, "src", "data.js"), "utf8");
  const readFlag = (name) => readFile(join(ROOT, "src", "assets", "flags", name + ".png"));
  const a = await buildData({ dataJsText, readFlag });
  const b = await buildData({ dataJsText, readFlag });
  assert.equal(JSON.stringify(a), JSON.stringify(b));
  assert.equal(RemoteData.validate(a).ok, true);
  assert.ok(Object.keys(a.civs).length >= 25);
  assert.equal(a.civs.vikings.cn, "维京");
  // 现有文明的旗帜都在 exe 里，不应内嵌
  assert.deepEqual(Object.keys(a.flags), []);
});

test("打包：基线之外的新文明，旗帜被内嵌；非 PNG 文件被拒绝", async () => {
  const dataJsText =
    'window.CIVS={"english":{"color":"#C3D1DF","flag":"english","cn":"英格兰","en":"English"},' +
    '"new_civ":{"color":"#112233","flag":"new_civ","cn":"","en":"New Civ"}};\nwindow.MAP_CN={"Altai":"阿尔泰"};\n';
  const png = Buffer.from(PNG_B64, "base64");
  const doc = await buildData({ dataJsText, readFlag: async () => png, baseline: BASELINE_FLAGS });
  assert.deepEqual(Object.keys(doc.flags), ["new_civ"]);
  assert.equal(doc.flags.new_civ, PNG_URL);
  await assert.rejects(buildData({ dataJsText, readFlag: async () => Buffer.from("<svg onload=alert(1)>") }), /不是 PNG/);
});
