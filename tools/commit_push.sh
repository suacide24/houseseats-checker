#!/bin/bash
# Commit the given files if they changed, and push (used by the workflows).
#   tools/commit_push.sh "message" file...
# Losing a push would repeat alerts or forget a hidden show, so it retries
# through transient GitHub errors and concurrent pushes.
message="$1"; shift
git config --local user.email "github-actions[bot]@users.noreply.github.com"
git config --local user.name "github-actions[bot]"
for file in "$@"; do
  if [ -f "$file" ]; then git add "$file"; fi
done
if git diff --staged --quiet; then
  echo "Nothing to commit"
  exit 0
fi
git commit -q -m "$message - $(date -u +'%Y-%m-%d %H:%M UTC')"
branch="$(git branch --show-current)"
for attempt in 1 2 3 4 5; do
  if git push; then exit 0; fi
  echo "Push failed (attempt $attempt of 5) - syncing and retrying"
  sleep $((attempt * 5))
  git pull --rebase -X theirs origin "$branch" || git rebase --abort || true
done
echo "::error::Could not push after 5 attempts"
exit 1
