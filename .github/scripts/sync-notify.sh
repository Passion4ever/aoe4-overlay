#!/usr/bin/env bash
# 由 .github/workflows/sync-check.yml 调用，在同步脚本跑完并通过校验之后：
#   1. src/ 有改动 → 直接提交到 main，并触发 Publish data 把在线数据发出去
#   2. 还有条目缺中文名 → 开 / 更新提醒 Issue；都补齐了 → 关掉 Issue
#
# 用法：sync-notify.sh <同步脚本的输出日志> <同步脚本写的结果摘要 JSON>
# 依赖环境变量：TITLE、GH_TOKEN、GITHUB_REPOSITORY、GITHUB_REPOSITORY_OWNER
set -euo pipefail

LOG="$1"
SUMMARY="$2"
TMP="${RUNNER_TEMP:-/tmp}"

# ── 1. 有改动就提交到 main ──
if [ -n "$(git status --porcelain -- src)" ]; then
  # 提交身份用仓库主人自己的 GitHub noreply 地址：贡献者列表里不会多出一个 github-actions[bot]
  git config user.name "$GITHUB_REPOSITORY_OWNER"
  git config user.email "39699976+${GITHUB_REPOSITORY_OWNER}@users.noreply.github.com"
  git add src/data.js src/assets
  git commit -q -m "chore(sync): 同步上游素材与文明、地图数据"
  # 极少数情况下运行期间 main 有了新提交：变基后重试一次
  if ! git push -q origin HEAD:main; then
    git pull -q --rebase origin main
    git push -q origin HEAD:main
  fi
  echo "已提交到 main：$(git rev-parse --short HEAD)"
  # 用 GITHUB_TOKEN 推送不会触发 push 类的 workflow，所以这里手动触发发布
  gh workflow run publish-data.yml --ref main
  echo "已触发 Publish data"
  # 同理，把这次提交同步到 Gitee 的 main。失败不影响前面已经完成的提交和发布
  if gh workflow run sync-gitee.yml --ref main; then
    echo "已触发 Sync Gitee"
  else
    echo "::warning::触发 Sync Gitee 失败，Gitee 的 main 会暂时落后，下次 main 有提交时会补上"
  fi
else
  echo "上游没有变化，不提交。"
fi

# ── 2. 缺中文名的条目 → 提醒 Issue ──
todo_count="$(node -p "const s=require('$SUMMARY'); s.todoCivs.length + s.todoMaps.length")"
issue="$(gh issue list --state open --limit 100 --json number,title \
  --jq "map(select(.title == \"$TITLE\"))[0].number // empty")"

if [ "$todo_count" = "0" ]; then
  if [ -n "$issue" ]; then
    gh issue close "$issue" --comment "所有条目都有中文名了，自动关闭。" > /dev/null
    echo "中文名已补齐，已关闭 Issue #$issue"
  else
    echo "没有待补中文的条目。"
  fi
  exit 0
fi

EDIT="https://github.com/${GITHUB_REPOSITORY}/edit/main/src/data.js"
BODY="$TMP/sync-issue.md"
{
  echo "每周同步检查：下面这些条目已经自动上线（旗帜、颜色、英文名都有），只是**还没有中文名**，横幅上暂时显示英文。"
  echo
  node -e "
    const s = require('$SUMMARY');
    if (s.todoCivs.length) {
      console.log('**文明（' + s.todoCivs.length + ' 个）** — 在 \`window.CIVS\` 里找到对应条目，填 \`\"cn\":\"\"\`：');
      console.log();
      for (const c of s.todoCivs) console.log('- \`' + c.slug + '\`（' + c.en + '）');
      console.log();
    }
    if (s.todoMaps.length) {
      console.log('**地图（' + s.todoMaps.length + ' 张）** — 在 \`window.MAP_CN\` 里找到对应条目，填引号里的中文：');
      console.log();
      for (const m of s.todoMaps) console.log('- \`' + m + '\`');
      console.log();
    }
  "
  echo "**怎么补**：[点这里直接编辑 \`src/data.js\`](${EDIT})，把空的引号填上，提交到 main。提交后在线数据会自动重新发布，用户下次打开程序就是中文，不用发新版。"
  echo
  echo "不想翻译也没关系，留空就一直显示英文。全部补齐后这个 Issue 会自动关闭。"
  echo
  echo "<details><summary>最近一次同步脚本输出</summary>"
  echo
  echo '```'
  cat "$LOG"
  echo '```'
  echo
  echo "</details>"
} > "$BODY"

if [ -n "$issue" ]; then
  gh issue edit "$issue" --body-file "$BODY" > /dev/null
  echo "已更新 Issue #$issue（待补 $todo_count 项）"
else
  # 只在新开 Issue 时 @ 一次，避免每周重复打扰
  { echo "@${GITHUB_REPOSITORY_OWNER}"; echo; cat "$BODY"; } > "$TMP/sync-issue-new.md"
  gh issue create --title "$TITLE" --body-file "$TMP/sync-issue-new.md"
  echo "已创建 Issue（待补 $todo_count 项）"
fi
