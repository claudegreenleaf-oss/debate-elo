#!/usr/bin/env bash
# Build the site here, then deploy it from the VPS to a Cloudflare Worker.
#
# The build has to happen on this machine: it reads data/bundle.json, which is
# gitignored and reproducible only by running the engine. The deploy happens on
# the VPS because that is where wrangler is authenticated — and because nothing
# with debater names should pass through the public GitHub repo on the way.
#
#     ./site/deploy.sh              # build, sync, deploy
#     ./site/deploy.sh --dry-run    # build and sync, stop before deploying
#
# First run only, on the VPS:
#   cd ~/debate-elo-site/worker
#   npx wrangler login              # prints a URL — open it in your own browser
#   npx wrangler secret put ACCESS_CODE
set -euo pipefail

cd "$(dirname "$0")/.."
HOST=${DEPLOY_HOST:-scotus-vps}
REMOTE=${DEPLOY_PATH:-'~/debate-elo-site'}
DRY=${1:-}

python3 site/build.py

# A partial dist deploys as a broken site rather than failing, so check first.
# bundle-riv.js and bundle-circ.js are deliberately absent when they were built
# for a different dataset, so they are not in this list.
for f in index.html support.js vendor/react.production.min.js \
         data/bundle-core.js data/bundle-history.js data/bundle-agg.js \
         data/bundle-results.js; do
  [ -s "site/dist/$f" ] || { echo "deploy: missing or empty site/dist/$f" >&2; exit 1; }
done
echo "deploy: site/dist is $(du -sh site/dist | cut -f1)"

ssh "$HOST" "mkdir -p $REMOTE/dist $REMOTE/worker"
# --delete so a file that stopped being built stops being served.
rsync -az --delete site/dist/   "$HOST:$REMOTE/dist/"
rsync -az          site/worker/ "$HOST:$REMOTE/worker/"
echo "deploy: synced to $HOST:$REMOTE"

if [ "$DRY" = "--dry-run" ]; then
  echo "deploy: --dry-run, stopping before wrangler"
  exit 0
fi

ssh "$HOST" "cd $REMOTE/worker && npx --yes wrangler@latest deploy"
