// 在线数据：让文明表 / 地图中文名 / 新文明旗帜不用发新版 exe 就能更新。
//
// 数据源是仓库 data 分支上的 data.json（由 scripts/build-data.mjs 生成、CI 发布）：
//   1. Gitee 接口（国内直连；与"检查更新"用的是同一类接口，带 CORS）
//   2. GitHub raw（备用）
// 拉到的数据先严格校验，再叠加到 exe 内置的 data.js 上；校验不过或断网就继续用
// 上一次缓存的好数据，再不行用内置数据。远端数据只当"数据"用：这里绝不执行远端脚本。
//
// 本文件既被 index.html 当普通脚本加载，也被 Node（测试、打包脚本）import，
// 所以不写 import/export，统一挂到 globalThis.RemoteData。
(function (root) {
  "use strict";

  const SCHEMA = 1;
  const CACHE_KEY = "aoe4overlay.remoteData.v1";
  const SOURCES = [
    { kind: "gitee", url: "https://gitee.com/api/v5/repos/Passion4ever/aoe4-overlay/contents/data.json?ref=data" },
    { kind: "raw", url: "https://raw.githubusercontent.com/Passion4ever/aoe4-overlay/data/data.json" },
  ];

  // ── 校验规则 ──
  // 这些值会被拼进 HTML 属性（旗帜文件名、颜色）和文本，所以格式卡死，任何一条不合格整份作废。
  const SLUG = /^[a-z0-9_]{1,48}$/;
  const COLOR = /^#[0-9a-fA-F]{6}$/;
  const PNG_DATA_URL = /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/;
  const MAX_TEXT_BYTES = 3 * 1024 * 1024; // 整份 data.json 上限
  const MAX_FLAG_CHARS = 200 * 1024; // 单张内嵌旗帜上限（正常约 16KB）
  const MAX_CIVS = 300;
  const MAX_MAPS = 3000;
  const MAX_FLAGS = 300;

  const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  // 普通文本：限长，不许控制字符和尖括号（显示时仍会转义，这里是第二道）
  const isText = (v, max) => typeof v === "string" && v.length <= max && !/[\u0000-\u001f\u007f<>]/.test(v);

  function validate(raw) {
    const fail = (error) => ({ ok: false, error });
    if (!isObj(raw)) return fail("不是对象");
    if (raw.schema !== SCHEMA) return fail("schema 不是 " + SCHEMA);
    if (!isObj(raw.civs) || !isObj(raw.maps)) return fail("缺 civs 或 maps");
    if (raw.flags !== undefined && !isObj(raw.flags)) return fail("flags 不是对象");

    const civs = {};
    const civKeys = Object.keys(raw.civs);
    if (!civKeys.length) return fail("civs 为空");
    if (civKeys.length > MAX_CIVS) return fail("civs 过多");
    for (const slug of civKeys) {
      const c = raw.civs[slug];
      if (!SLUG.test(slug)) return fail("文明 slug 不合法: " + slug.slice(0, 60));
      if (!isObj(c)) return fail("文明条目不是对象: " + slug);
      if (typeof c.color !== "string" || !COLOR.test(c.color)) return fail("颜色不合法: " + slug);
      if (typeof c.flag !== "string" || !SLUG.test(c.flag)) return fail("旗帜名不合法: " + slug);
      if (!isText(c.cn, 24)) return fail("中文名不合法: " + slug);
      if (!isText(c.en, 48)) return fail("英文名不合法: " + slug);
      civs[slug] = { color: c.color, flag: c.flag, cn: c.cn, en: c.en };
    }

    const maps = {};
    const mapKeys = Object.keys(raw.maps);
    if (mapKeys.length > MAX_MAPS) return fail("maps 过多");
    for (const en of mapKeys) {
      if (!en || !isText(en, 80)) return fail("地图英文名不合法");
      if (!isText(raw.maps[en], 40)) return fail("地图中文名不合法: " + en);
      maps[en] = raw.maps[en];
    }

    const flags = {};
    const flagKeys = Object.keys(raw.flags || {});
    if (flagKeys.length > MAX_FLAGS) return fail("flags 过多");
    for (const name of flagKeys) {
      const v = raw.flags[name];
      if (!SLUG.test(name)) return fail("内嵌旗帜名不合法");
      if (typeof v !== "string" || v.length > MAX_FLAG_CHARS || !PNG_DATA_URL.test(v))
        return fail("内嵌旗帜不是合法的 PNG data URL: " + name);
      flags[name] = v;
    }

    return { ok: true, data: { schema: SCHEMA, rev: isText(raw.rev, 64) ? raw.rev : "", civs, maps, flags } };
  }

  // ── 叠加到内置数据上 ──
  // 远端有的条目以远端为准；但远端留空的中文名不会冲掉内置已有的中文名。
  // 内置有而远端没有的条目保留（远端数据不负责"删除"）。
  function merge(bundled, remote) {
    const bCivs = (bundled && bundled.civs) || {};
    const bMaps = (bundled && bundled.maps) || {};
    const civs = {};
    for (const slug of Object.keys(bCivs)) civs[slug] = Object.assign({}, bCivs[slug]);
    const maps = Object.assign({}, bMaps);
    if (!remote) return { civs, maps, flags: {} };
    for (const slug of Object.keys(remote.civs)) {
      const r = remote.civs[slug];
      const b = bCivs[slug] || {};
      civs[slug] = { color: r.color, flag: r.flag, cn: r.cn || b.cn || "", en: r.en || b.en || "" };
    }
    for (const en of Object.keys(remote.maps)) {
      if (remote.maps[en] || !(en in maps)) maps[en] = remote.maps[en] || maps[en] || "";
    }
    return { civs, maps, flags: Object.assign({}, remote.flags) };
  }

  // ── 拉取 ──
  function decodeBase64Utf8(b64) {
    const bin = root.atob(String(b64).replace(/\s+/g, ""));
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  }

  async function fetchText(source, fetchImpl, timeoutMs) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeoutMs);
    try {
      // no-referrer + omit：不把本机页面地址和任何凭据带给数据源
      const r = await fetchImpl(source.url, { signal: ctl.signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      if (source.kind === "gitee") {
        // Gitee 接口返回 {encoding:"base64", content:"..."}；文件不存在时返回 []
        const j = await r.json();
        if (!isObj(j) || j.encoding !== "base64" || typeof j.content !== "string") throw new Error("Gitee 接口未返回文件内容");
        if (j.content.length > MAX_TEXT_BYTES * 1.4) throw new Error("文件过大");
        return decodeBase64Utf8(j.content);
      }
      const text = await r.text();
      if (text.length > MAX_TEXT_BYTES) throw new Error("文件过大");
      return text;
    } finally {
      clearTimeout(timer);
    }
  }

  // 依次尝试各数据源，返回第一份校验通过的数据；全部失败则抛错（错误信息含每个源的原因）
  async function fetchRemote(opts) {
    const o = opts || {};
    const fetchImpl = o.fetchImpl || root.fetch.bind(root);
    const sources = o.sources || SOURCES;
    const timeoutMs = o.timeoutMs || 10000;
    const errors = [];
    for (const source of sources) {
      try {
        const text = await fetchText(source, fetchImpl, timeoutMs);
        const res = validate(JSON.parse(text));
        if (!res.ok) throw new Error("校验未通过：" + res.error);
        return res.data;
      } catch (e) {
        errors.push(source.kind + ": " + ((e && e.message) || e));
      }
    }
    throw new Error("在线数据全部获取失败（" + errors.join("；") + "）");
  }

  // ── 本地缓存（上一次拉到的好数据，断网时用）──
  function loadCache(storage) {
    try {
      const raw = storage.getItem(CACHE_KEY);
      if (!raw) return null;
      const res = validate(JSON.parse(raw).data);
      return res.ok ? res.data : null;
    } catch (e) {
      return null;
    }
  }

  function saveCache(storage, data) {
    try {
      storage.setItem(CACHE_KEY, JSON.stringify({ savedAt: Date.now(), data }));
      return true;
    } catch (e) {
      return false; // 存不下（配额等）不影响本次使用
    }
  }

  root.RemoteData = { SCHEMA, CACHE_KEY, SOURCES, validate, merge, fetchRemote, loadCache, saveCache, decodeBase64Utf8 };
})(typeof globalThis !== "undefined" ? globalThis : this);
