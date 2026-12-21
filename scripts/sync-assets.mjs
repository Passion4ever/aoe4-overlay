// 半自动维护素材 / 文明数据：跟踪上游 aoe4world/overlay
//
// 做四件事：
//   1. 同步 flags / badges 图片：对比上游目录，缺啥下啥（文件名与上游一字不差）
//   2. 检测新文明：上游 query.ts 的 CIVILIZATIONS 表里有、而本地 data.js 没有的 → 报警
//   3. 半自动补 data.js：把新文明的 color / flag / en(英文名) 自动填好写进 data.js，cn 中文名留空等你补
//      （cn 为空时横幅显示 en，所以不补也能看，只是英文）
//   4. 检测新地图：aoe4world 地图表里有、而 MAP_CN 没有的 → 以空字符串占位写进 data.js 等你翻译
//      （空翻译时横幅显示英文原名）
//
// 每周由 .github/workflows/sync-check.yml 自动跑一次：有变化就直接提交到 main 并发布在线数据，
// 还缺中文名的条目汇总到一个 Issue 里提醒。
//
// 环境变量 SYNC_SUMMARY=<文件路径>：把本次结果写成 JSON（给 CI 用）。
//
// 用法：
//   node scripts/sync-assets.mjs          下载缺失图片 + 把新文明写入 data.js（cn 留空）
//   node scripts/sync-assets.mjs --dry    只报告差异，不下载、不改任何文件
//
// 中文名(cn) 和地图翻译(MAP_CN) 是翻译活，机器填不了，永远得人工。本脚本只把这一步缩到最小。

import { readFile, writeFile, access, mkdir, readdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const DATA_JS = join(ROOT, "src", "data.js");
const FLAGS_DIR = join(ROOT, "src", "assets", "flags");
const BADGES_DIR = join(ROOT, "src", "assets", "badges");

const REPO = "aoe4world/overlay";
const BRANCH = "main";
const RAW = (p) => `https://raw.githubusercontent.com/${REPO}/${BRANCH}/${p}`;
const API = (p) => `https://api.github.com/repos/${REPO}/contents/${p}?ref=${BRANCH}`;

const DRY = process.argv.includes("--dry");
const log = (...a) => console.log(...a);

async function exists(p) {
  try { await access(p); return true; } catch { return false; }
}

// 所有请求带超时：GitHub 偶尔会卡住不回，原生 fetch 默认要等几分钟才失败
const TIMEOUT_MS = 20000;
const get = (url, init = {}) => fetch(url, { ...init, signal: AbortSignal.timeout(TIMEOUT_MS) });

async function fetchText(url) {
  const r = await get(url);
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.text();
}

// 列上游目录文件名；失败(限流/网络)返回 null，调用方自行降级
async function listDir(path) {
  try {
    const r = await get(API(path), { headers: { "User-Agent": "aoe4-overlay-sync" } });
    if (!r.ok) return null;
    const j = await r.json();
    if (!Array.isArray(j)) return null;
    return j.filter((e) => e.type === "file").map((e) => e.name);
  } catch { return null; }
}

async function download(remotePath, destPath) {
  const r = await get(RAW(remotePath));
  if (!r.ok) throw new Error(`下载失败 ${r.status}: ${remotePath}`);
  const buf = Buffer.from(await r.arrayBuffer());
  await writeFile(destPath, buf);
}

// ---- 1. 解析上游文明表 query.ts -> { slug: {color, flag} } ----
async function fetchUpstreamCivs() {
  const src = await fetchText(RAW("src/overlay/query.ts"));
  const block = src.match(/CIVILIZATIONS[^=]*=\s*\{([\s\S]*?)\n\};/);
  if (!block) throw new Error("没在上游 query.ts 里找到 CIVILIZATIONS 表，上游结构可能变了");
  const civs = {};
  // 形如:  abbasid_dynasty: { name: "...", color: "#5D6063", flag: FLAGS.abbasid_dynasty },
  // （上游的 flag 名现在与文明 slug 一致，本地 flags 文件名和 data.js 的 flag 字段也跟着用 slug）
  const re = /(\w+):\s*\{([^}]*?)\}/g;
  let m;
  while ((m = re.exec(block[1]))) {
    const body = m[2];
    const color = body.match(/color:\s*"(#[0-9A-Fa-f]+)"/);
    const flag = body.match(/flag:\s*FLAGS\.(\w+)/);
    const name = body.match(/name:\s*"([^"]*)"/);
    if (!color || !flag) continue; // 不像文明条目，跳过
    civs[m[1]] = { color: color[1], flag: flag[1], en: name ? name[1] : "" };
  }
  if (!Object.keys(civs).length) throw new Error("上游 CIVILIZATIONS 表解析出 0 个文明，上游写法可能变了");
  return civs;
}

// ---- 2. 读 / 写本地 data.js 的 CIVS 与 MAP_CN ----
const CIVS_RE = /window\.CIVS=(\{[\s\S]*?\});/;
const MAPS_RE = /window\.MAP_CN=(\{[\s\S]*?\});/;

async function readLocalData() {
  const text = await readFile(DATA_JS, "utf8");
  const c = text.match(CIVS_RE);
  if (!c) throw new Error("data.js 里没找到 window.CIVS={...};");
  const m = text.match(MAPS_RE);
  if (!m) throw new Error("data.js 里没找到 window.MAP_CN={...};");
  return { text, civs: JSON.parse(c[1]), maps: JSON.parse(m[1]) };
}

// 只替换对应的那一段，其余内容与注释原样保留（用函数替换，避免 JSON 里的 $ 被当成占位符）
const putCivs = (text, civs) => text.replace(CIVS_RE, () => "window.CIVS=" + JSON.stringify(civs) + ";");
const putMaps = (text, maps) => text.replace(MAPS_RE, () => "window.MAP_CN=" + JSON.stringify(maps) + ";");

// ---- 3. aoe4world 地图表 -> 去重后的基础图名 ----
// 与前端 index.html 的 mapName() 同一套规则：锦标赛图 "EGC - Basin" / "EGC - Basin (old)" 归到基础名 "Basin"
const mapBase = (en) => (en || "").replace(/^[A-Za-z]+(:[A-Za-z]+)? - /, "").replace(/\s*\(old\)\s*$/i, "");

async function fetchMapNames() {
  const list = JSON.parse(await fetchText("https://aoe4world.com/api/v0/maps"));
  if (!Array.isArray(list) || !list.length) throw new Error("地图接口返回的不是非空数组");
  return list.map((x) => x.name).filter(Boolean);
}

// ---- 图片同步 ----
async function syncImages(label, dirPath, localExt, remoteDir, fallbackNames) {
  if (!DRY) await mkdir(dirPath, { recursive: true });
  let names = await listDir(remoteDir);
  const listed = !!names;
  if (!names) {
    log(`  ⚠ 无法列出上游 ${label} 目录(可能 GitHub API 限流)，降级为只补已知缺失项`);
    names = fallbackNames;
  }
  names = names.filter((n) => n.endsWith(localExt));
  // 本地有、上游没有：多半是上游改了文件名（2026-10 上游把 flags 统一改成文明 slug 就是这种情况）。
  // 只报告不删，避免误删你自己加的图；拿到完整上游列表时才判断，降级模式下不报。
  if (listed) {
    const local = (await readdir(dirPath).catch(() => [])).filter((n) => n.endsWith(localExt));
    const extra = local.filter((n) => !names.includes(n));
    if (extra.length)
      log(`  ⚠ ${label} 本地有、上游没有（上游可能改名了，请核对）: ${extra.join(", ")}`);
  }
  let missing = 0;
  for (const name of names) {
    const dest = join(dirPath, name);
    if (await exists(dest)) continue;
    missing++;
    log(`  ↓ ${DRY ? "缺(将下载)" : "下载"} ${label}/${name}`);
    if (!DRY) await download(`${remoteDir}/${name}`, dest);
  }
  if (missing === 0) log(`  ✓ ${label} 已是最新`);
}

async function main() {
  log(`同步上游 ${REPO}@${BRANCH}${DRY ? "  [dry-run 只报告]" : ""}\n`);

  // 文明差异
  log("【文明】");
  const upstream = await fetchUpstreamCivs();
  const data = await readLocalData();
  let text = data.text;
  const local = data.civs;
  const newSlugs = Object.keys(upstream).filter((s) => !(s in local));
  const goneSlugs = Object.keys(local).filter((s) => !(s in upstream));

  if (goneSlugs.length) log(`  ℹ 本地有、上游已无（一般不用动）: ${goneSlugs.join(", ")}`);

  const merged = { ...local };
  if (!newSlugs.length) {
    log("  ✓ 没有新文明，data.js 文明表已覆盖上游全部");
  } else {
    log(`  ⚠ 发现 ${newSlugs.length} 个新文明：`);
    for (const slug of newSlugs) {
      const u = upstream[slug];
      merged[slug] = { color: u.color, flag: u.flag, cn: "", en: u.en }; // cn 留空等人工，先显示 en
      log(`     ${slug}  (${u.en}, flag=${u.flag}, color=${u.color})  → cn 待填`);
    }
  }
  // 已有文明补/更新英文名（上游改名时跟着改）；中文名、颜色、旗帜不动
  const enFixed = [];
  for (const slug of Object.keys(local)) {
    const u = upstream[slug];
    if (u && u.en && merged[slug].en !== u.en) {
      merged[slug] = { ...merged[slug], en: u.en };
      enFixed.push(slug);
    }
  }
  if (enFixed.length) log(`  ✏ 补/更新英文名 ${enFixed.length} 个: ${enFixed.join(", ")}`);
  if (newSlugs.length || enFixed.length) text = putCivs(text, merged);
  log("");

  // 地图差异（aoe4world 接口挂了不影响其余同步，只跳过这一段）
  log("【地图】");
  const maps = { ...data.maps };
  let newMaps = [];
  try {
    const names = await fetchMapNames();
    const seen = new Set();
    for (const en of names) {
      const base = mapBase(en);
      if (en in maps || base in maps || seen.has(base)) continue;
      seen.add(base);
      newMaps.push(base);
    }
    if (!newMaps.length) log(`  ✓ 没有新地图（接口共 ${names.length} 条）`);
    else {
      log(`  ⚠ 发现 ${newMaps.length} 张没有中文名的地图：`);
      for (const base of newMaps) { maps[base] = ""; log(`     ${base}  → 中文待填`); }
      text = putMaps(text, maps);
    }
  } catch (e) {
    newMaps = [];
    log(`  ⚠ 取不到 aoe4world 地图表，本次跳过地图检测：${e.message}`);
  }
  log("");

  if (text !== data.text) {
    if (DRY) log("  (dry-run：data.js 有待写入的改动，未写)\n");
    else { await writeFile(DATA_JS, text, "utf8"); log("  ✏ 已写入 data.js\n"); }
  }

  // 图片同步（flags 的兜底名取自上游文明表的 flag 字段 + unknown）
  log("【flags 图片】");
  const flagFallback = [...new Set(Object.values(upstream).map((c) => c.flag + ".png")), "unknown.png"];
  await syncImages("flags", FLAGS_DIR, ".png", "src/assets/flags", flagFallback);

  // 兜底：solo/team × 段位×档位 + unranked
  const tiers = ["bronze", "silver", "gold", "platinum", "diamond", "conqueror"];
  const badgeStems = [];
  for (const side of ["solo", "team"]) {
    for (const t of tiers) for (const n of [1, 2, 3]) badgeStems.push(`${side}_${t}_${n}`);
    badgeStems.push(`${side}_unranked`);
  }

  log("【badges 默认风格(svg)】");
  await syncImages("badges/default", join(BADGES_DIR, "default"), ".svg",
    "src/assets/badges/s3", badgeStems.map((s) => s + ".svg"));

  log("【badges 游戏原版(png)】");
  await syncImages("badges/ingame", join(BADGES_DIR, "ingame"), ".png",
    "src/assets/badges/s3_ingame", badgeStems.map((s) => s + ".png"));

  // 待办汇总：不管是这次新加的还是以前留空的，都列出来
  const todoCivs = Object.keys(merged).filter((s) => !merged[s].cn);
  const todoMaps = Object.keys(maps).filter((k) => !maps[k]);
  log("\n【待人工补中文】");
  if (!todoCivs.length && !todoMaps.length) log("  ✓ 没有");
  if (todoCivs.length) log(`  文明 ${todoCivs.length} 个（现显示英文名）: ${todoCivs.map((s) => `${s}=${merged[s].en || s}`).join("、")}`);
  if (todoMaps.length) log(`  地图 ${todoMaps.length} 张（现显示英文名）: ${todoMaps.join("、")}`);

  if (process.env.SYNC_SUMMARY) {
    await writeFile(process.env.SYNC_SUMMARY, JSON.stringify({
      newCivs: newSlugs.map((s) => ({ slug: s, en: merged[s].en || s })),
      newMaps,
      todoCivs: todoCivs.map((s) => ({ slug: s, en: merged[s].en || s })),
      todoMaps,
    }, null, 2), "utf8");
  }

  log("\n完成。" + (DRY ? "（dry-run，未改动任何文件）" : ""));
}

main().catch((e) => { console.error("出错：", e.message); process.exit(1); });
