#!/usr/bin/env bash
# 由 .github/workflows/sync-check.yml 调用：同步脚本跑完后，如果 src/ 有改动，
# 就把改动提交到 $BRANCH 分支并开 PR（开不了就开 Issue）。
#
# 用法：sync-notify.sh <同步脚本的输出日志>
# 依赖环境变量：BRANCH、TITLE、GH_TOKEN、GITHUB_REPOSITORY、GITHUB_REPOSITORY_OWNER
set -euo pipefail

LOG="$1"
BASE="${GITHUB_REF_NAME:-main}"
TMP="${RUNNER_TEMP:-/tmp}"

if [ -z "$(git status --porcelain -- src)" ]; then
  echo "没有变化，结束。"
  exit 0
fi

# 提交身份用仓库主人自己的 GitHub noreply 地址：这些改动合并后作者仍然只有你，
# 贡献者列表里不会多出一个 github-actions[bot]。
git config user.name "$GITHUB_REPOSITORY_OWNER"
git config user.email "39699976+${GITHUB_REPOSITORY_OWNER}@users.noreply.github.com"

git switch -C "$BRANCH"
git add src/data.js src/assets
git commit -q -m "chore(sync): 同步上游素材与文明、地图数据"

# 内容和上次推的完全一样就不重复推，免得每周把同一个 PR 刷一遍
if git fetch -q origin "$BRANCH" 2>/dev/null \
  && [ "$(git rev-parse 'HEAD^{tree}')" = "$(git rev-parse 'FETCH_HEAD^{tree}')" ]; then
  echo "分支内容与上次一致，不重复推送。"
else
  git push -q --force origin "$BRANCH"
  echo "已推送 $BRANCH"
fi

COMPARE="https://github.com/${GITHUB_REPOSITORY}/compare/${BASE}...${BRANCH}?expand=1"
BODY="$TMP/sync-body.md"
{
  echo "@${GITHUB_REPOSITORY_OWNER} 每周同步检查发现上游有更新，改动已放在 \`${BRANCH}\` 分支。"
  echo
  echo "- 旗帜、颜色、英文名已自动填好；**中文名需要你补**：在 Files changed 里编辑 \`src/data.js\`，把空的 \`\"cn\":\"\"\` 或 \`\"地图名\":\"\"\` 填上。"
  echo "- 不想翻译可以直接合并：留空的条目横幅会显示英文名，之后不会再重复提醒。"
  echo "- 合并时选 **Create a merge commit** 或 **Rebase and merge**，提交作者保持是你本人。"
  echo "- 这里只更新数据，不发版。要让用户拿到，合并后照旧改版本号、推 \`v*\` 标签。"
  echo
  echo "<details open><summary>同步脚本输出</summary>"
  echo
  echo '```'
  cat "$LOG"
  echo '```'
  echo
  echo "</details>"
} > "$BODY"

# 已有打开的 PR：更新说明即可
pr="$(gh pr list --head "$BRANCH" --state open --json number --jq '.[0].number // empty')"
if [ -n "$pr" ]; then
  gh pr edit "$pr" --body-file "$BODY" > /dev/null
  echo "已更新 PR #$pr"
  exit 0
fi

# 没有 PR：先试着开一个
if gh pr create --base "$BASE" --head "$BRANCH" --title "$TITLE" --body-file "$BODY"; then
  echo "已创建 PR"
  exit 0
fi

# 仓库不允许 Actions 建 PR（GitHub 默认设置）：退而开 Issue，附一键建 PR 的链接
echo "建 PR 失败（多半是仓库设置不允许 Actions 建 PR），改为开 Issue。"
ISSUE_BODY="$TMP/sync-issue.md"
{
  echo "**[点这里一键创建 PR](${COMPARE})**"
  echo
  cat "$BODY"
} > "$ISSUE_BODY"

issue="$(gh issue list --state open --limit 100 --json number,title \
  --jq "map(select(.title == \"$TITLE\"))[0].number // empty")"
if [ -n "$issue" ]; then
  gh issue edit "$issue" --body-file "$ISSUE_BODY" > /dev/null
  echo "已更新 Issue #$issue"
else
  gh issue create --title "$TITLE" --body-file "$ISSUE_BODY"
  echo "已创建 Issue"
fi
