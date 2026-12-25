#!/bin/bash
# Replaces the "live" branch with one fresh commit, so old data never piles up in the repo.
set -e
cd live
export GIT_AUTHOR_NAME="recon-live" GIT_AUTHOR_EMAIL="actions@github.com"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
git add -A
commit=$(git commit-tree "$(git write-tree)" -m "Live recon $(date -u +%Y-%m-%dT%H:%MZ)")
git push --force --quiet origin "$commit:refs/heads/live"
