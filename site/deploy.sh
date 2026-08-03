#!/usr/bin/env bash
# Publish site/dist to GitHub Pages.
#
# The build has to happen here, not in CI: it reads data/bundle.json, which is
# 16.8 MB, gitignored, and reproducible only by running the engine. So this
# builds locally and pushes the result to an orphan `gh-pages` branch.
#
# Orphan + force is deliberate. dist/ is ~8.5 MB of generated data that changes
# wholesale on every publish; an ordinary branch would add a fresh 8.5 MB to the
# monorepo on every deploy. An orphan branch force-pushed each time has exactly
# one commit, so the old blobs become unreachable and GitHub eventually collects
# them. Nothing generated ever lands on main.
#
#     ./site/deploy.sh            # build, then publish
#     ./site/deploy.sh --dry-run  # build and report, publish nothing
#
# One-time setup, after the first run:
#   Settings -> Pages -> Source: "Deploy from a branch", branch gh-pages, folder /
set -euo pipefail

cd "$(dirname "$0")/.."
DIST="site/dist"
BRANCH="gh-pages"
DRY=${1:-}

python3 site/build.py

# A partial dist deploys as a broken site rather than failing, so check first.
for f in index.html support.js vendor/react.production.min.js \
         data/bundle-core.js data/bundle-history.js data/bundle-agg.js \
         data/bundle-riv.js data/bundle-circ.js; do
  [ -s "$DIST/$f" ] || { echo "deploy: missing or empty $DIST/$f" >&2; exit 1; }
done

SIZE=$(du -sh "$DIST" | cut -f1)
echo "deploy: $DIST is $SIZE"

if [ "$DRY" = "--dry-run" ]; then
  echo "deploy: --dry-run, stopping before publish"
  exit 0
fi

REMOTE=$(git remote get-url origin)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

cp -R "$DIST"/. "$TMP"/
# Pages runs Jekyll by default, which ignores files and directories starting
# with an underscore and rewrites some content. This turns that off.
touch "$TMP/.nojekyll"

git -C "$TMP" init -q
git -C "$TMP" checkout -q -b "$BRANCH"
git -C "$TMP" add -A
# This repo has no user.name/user.email set - commits here take their identity
# from the system default - so fall back to whoever authored the last commit
# rather than failing with "empty ident name".
NAME=$(git config user.name || true)
MAIL=$(git config user.email || true)
[ -n "$NAME" ] || NAME=$(git log -1 --format='%an')
[ -n "$MAIL" ] || MAIL=$(git log -1 --format='%ae')
git -C "$TMP" -c user.email="$MAIL" -c user.name="$NAME" \
              commit -q -m "Debate Elo site: $(date -u '+%Y-%m-%d %H:%M UTC')"
git -C "$TMP" push -q --force "$REMOTE" "$BRANCH"

# owner/repo out of either git@host:owner/repo.git or https://host/owner/repo.git.
# Done with shell parameter expansion rather than sed: BSD sed has no lazy
# quantifier, so the obvious one-liner works on Linux and fails on macOS.
SLUG=${REMOTE%.git}
SLUG=${SLUG##*:}
OWNER=$(basename "$(dirname "$SLUG")")
REPO=$(basename "$SLUG")
echo "deploy: pushed $BRANCH to $SLUG"
echo "deploy: https://${OWNER}.github.io/${REPO}/"
