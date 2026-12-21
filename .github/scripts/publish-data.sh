#!/usr/bin/env bash
# 由 .github/workflows/publish-data.yml 调用：把生成好的 data.json 提交到 data 分支，
# 推到 GitHub 和 Gitee，然后从两边各读一次，确认用户实际能拿到的就是这一份。
#
# 用法：publish-data.sh <data.json 路径>
# 依赖环境变量：GITEE_TOKEN、GH_TOKEN、GITHUB_REPOSITORY、GITHUB_REPOSITORY_OWNER
set -euo pipefail

SRC="$1"
BRANCH="data"
TMP="${RUNNER_TEMP:-/tmp}"
WORK="$TMP/data-branch"
GITEE_API="https://gitee.com/api/v5/repos/${GITHUB_REPOSITORY}/contents/data.json?ref=${BRANCH}"

want="$(sha256sum "$SRC" | cut -d' ' -f1)"
echo "本次 data.json sha256=$want"

# ── 1. 准备 data 分支的工作目录（分支不存在就新建一个没有历史的）──
git worktree add -q --detach "$WORK"
cd "$WORK"
if git fetch -q origin "$BRANCH" 2>/dev/null; then
  git checkout -q -B "$BRANCH" FETCH_HEAD
else
  git checkout -q --orphan "$BRANCH"
  git rm -rfq . 2>/dev/null || true
fi

cp "$SRC" data.json
cat > README.md <<'EOF'
# 在线数据（自动生成，请勿手改）

`data.json` 由 `main` 分支的 `scripts/build-data.mjs` 生成，CI 自动发布到这里。
程序启动时读取它来更新文明表、地图中文名和新文明旗帜。要改内容请改 `main` 上的 `src/data.js`。
EOF

git config user.name "$GITHUB_REPOSITORY_OWNER"
git config user.email "39699976+${GITHUB_REPOSITORY_OWNER}@users.noreply.github.com"
git add data.json README.md
if git diff --cached --quiet; then
  echo "data 分支内容没有变化，不新增提交。"
else
  rev="$(node -p "require('./data.json').rev")"
  git commit -q -m "data: ${rev}"
  echo "已提交 data: ${rev}"
fi

# ── 2. 推送（没有新提交时也推一次，保证两边和本地一致）──
git push -q origin "HEAD:refs/heads/${BRANCH}"
echo "已推送到 GitHub ${BRANCH} 分支"

gitee_ok=1
if [ -z "${GITEE_TOKEN:-}" ]; then
  echo "::error::没有配置 GITEE_TOKEN，无法发布到 Gitee（国内用户读的是 Gitee）"
  gitee_ok=0
# data 分支是纯生成物，以 GitHub 这边为准，所以对 Gitee 用强制推送
elif ! git push -q --force "https://${GITHUB_REPOSITORY_OWNER}:${GITEE_TOKEN}@gitee.com/${GITHUB_REPOSITORY}.git" "HEAD:refs/heads/${BRANCH}" 2> "$TMP/gitee-push.err"; then
  # 错误信息里可能带着含令牌的地址，打印前抹掉
  sed -E 's#https://[^@ ]*@#https://***@#g' "$TMP/gitee-push.err" >&2
  echo "::error::推送到 Gitee 失败"
  gitee_ok=0
else
  echo "已推送到 Gitee ${BRANCH} 分支"
fi

# ── 3. 回读验证：按客户端的方式各读一次，比对内容 ──
check() { # check <名字> <取回 data.json 内容的命令...>
  local name="$1"; shift
  local got=""
  for _ in 1 2 3 4 5 6; do
    got="$("$@" 2>/dev/null | sha256sum | cut -d' ' -f1 || true)"
    [ "$got" = "$want" ] && { echo "✓ ${name} 读到的内容一致"; return 0; }
    sleep 10 # 两边都有缓存 / 传播延迟
  done
  echo "::error::${name} 读到的内容与本次发布不一致（期望 ${want}，实际 ${got}）"
  return 1
}
from_gitee() { curl -fsS -m 30 "$GITEE_API" | node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{const j=JSON.parse(s);process.stdout.write(Buffer.from(j.content,"base64"))})'; }
# GitHub 这边读接口而不是 raw 地址：raw 有几分钟 CDN 缓存，刚发布完读到旧内容是正常的，不该算失败
from_github() { gh api -H "Accept: application/vnd.github.raw+json" "repos/${GITHUB_REPOSITORY}/contents/data.json?ref=${BRANCH}"; }

status=0
check "GitHub data 分支" from_github || status=1
if [ "$gitee_ok" = 1 ]; then check "Gitee 接口" from_gitee || status=1; else status=1; fi
exit "$status"
