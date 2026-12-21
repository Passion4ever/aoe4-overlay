// 把 src/data.js + 新文明旗帜打包成在线数据 data.json（客户端由 src/remote-data.js 读取）。
//
// 用法：
//   node scripts/build-data.mjs            生成 dist-data/data.json
//   node scripts/build-data.mjs <目录>     生成到指定目录
//   node scripts/build-data.mjs --check    只校验能否生成，不写文件
//
// 旗帜处理：BASELINE_FLAGS 里的旗帜每个支持在线数据的 exe 都自带，不用下发；
// 之后新增的文明，旗帜以 PNG data URL 内嵌进 data.json，客户端一次请求就能拿全。
// 输出是确定性的（同样的输入 → 同样的字节），CI 据此判断"有没有变化、要不要发布"。

import { readFile, writeFile, mkdir } from "node:fs/promises";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { dirname, join, resolve } from "node:path";
import "../src/remote-data.js";

const { RemoteData } = globalThis;
const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const DATA_JS = join(ROOT, "src", "data.js");
const FLAGS_DIR = join(ROOT, "src", "assets", "flags");

// 第一个支持在线数据的版本（v1.4.0）自带的旗帜。只增不减：从这里删掉一项，
// 等于假设所有用户的 exe 里都没有那张图，会白白多下发一张。新文明不要加进来。
export const BASELINE_FLAGS = [
  "abbasid_dynasty", "ayyubids", "byzantines", "chinese", "delhi_sultanate", "english", "french",
  "golden_horde", "holy_roman_empire", "house_of_lancaster", "japanese", "jeanne_darc", "jin_dynasty",
  "knights_templar", "macedonian_dynasty", "malians", "mongols", "order_of_the_dragon", "ottomans",
  "rus", "scots", "sengoku_daimyo", "tughlaq_dynasty", "vikings", "zhu_xis_legacy",
];

const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

const sortKeys = (obj) => Object.fromEntries(Object.keys(obj).sort().map((k) => [k, obj[k]]));

export async function buildData({ dataJsText, readFlag, baseline = BASELINE_FLAGS }) {
  const c = dataJsText.match(/window\.CIVS=(\{[\s\S]*?\});/);
  const m = dataJsText.match(/window\.MAP_CN=(\{[\s\S]*?\});/);
  if (!c || !m) throw new Error("data.js 里没找到 window.CIVS / window.MAP_CN");
  const srcCivs = JSON.parse(c[1]);
  const srcMaps = JSON.parse(m[1]);

  const civs = {};
  for (const slug of Object.keys(srcCivs).sort()) {
    const v = srcCivs[slug];
    civs[slug] = { color: v.color, flag: v.flag, cn: v.cn || "", en: v.en || "" };
  }

  const flags = {};
  const base = new Set(baseline);
  for (const name of [...new Set(Object.values(civs).map((v) => v.flag))].sort()) {
    if (base.has(name)) continue;
    const buf = await readFlag(name);
    if (buf.length < PNG_MAGIC.length || !buf.subarray(0, PNG_MAGIC.length).equals(PNG_MAGIC))
      throw new Error(`旗帜 ${name}.png 不是 PNG 文件`);
    flags[name] = "data:image/png;base64," + buf.toString("base64");
  }

  const body = { schema: RemoteData.SCHEMA, civs, maps: sortKeys(srcMaps), flags };
  // rev：内容指纹，方便排查"用户拿到的是哪一版数据"
  const rev = createHash("sha256").update(JSON.stringify(body)).digest("hex").slice(0, 12);
  const doc = { schema: body.schema, rev, civs: body.civs, maps: body.maps, flags: body.flags };

  // 用和客户端完全相同的规则校验：客户端会拒收的数据不允许发布出去
  const res = RemoteData.validate(doc);
  if (!res.ok) throw new Error("生成的数据通不过客户端校验：" + res.error);
  return doc;
}

async function main() {
  const args = process.argv.slice(2);
  const check = args.includes("--check");
  const outDir = resolve(args.find((a) => !a.startsWith("--")) || join(ROOT, "dist-data"));

  const doc = await buildData({
    dataJsText: await readFile(DATA_JS, "utf8"),
    readFlag: (name) => readFile(join(FLAGS_DIR, name + ".png")),
  });
  const text = JSON.stringify(doc) + "\n";
  const summary = `文明 ${Object.keys(doc.civs).length} 个，地图 ${Object.keys(doc.maps).length} 张，内嵌旗帜 ${Object.keys(doc.flags).length} 张，${(Buffer.byteLength(text) / 1024).toFixed(1)} KB，rev=${doc.rev}`;
  if (check) {
    console.log("✓ 校验通过：" + summary);
    return;
  }
  await mkdir(outDir, { recursive: true });
  await writeFile(join(outDir, "data.json"), text, "utf8");
  console.log(`✓ 已生成 ${join(outDir, "data.json")}：${summary}`);
}

// 被测试 import 时不执行
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((e) => { console.error("出错：", e.message); process.exit(1); });
}
