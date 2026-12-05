#!/usr/bin/env bash
set -euo pipefail
umask 077

base=${UAT_DEPLOY_DIR:-"$HOME/deploy/aipartner"}
audio_env_file=${AUDIO_WORKER_ENV_FILE:-"$base/.env.audio"}
source_dir="$base/source"
repository=${UAT_REPOSITORY:-https://github.com/18235844770/AiPartner.git}
branch=uat1.0
project=docker

mkdir -p "$base/releases" "$base/backups"
exec 9>"$base/.deployment.lock"
flock -n 9 || { echo 'Another UAT deployment is running.' >&2; exit 1; }

docker() { sudo -n docker "$@"; }

# Keep the existing server credentials and Compose project/volumes.
env_file=$(docker inspect "${project}-api-1" \
  --format '{{index .Config.Labels "com.docker.compose.project.environment_file"}}')
cache_image=${UAT_UV_CACHE_IMAGE:-$(docker inspect "${project}-api-1" --format '{{.Config.Image}}')}
test -r "$env_file"

export GIT_TERMINAL_PROMPT=0
if [[ ! -d "$source_dir/.git" ]]; then
  git clone --depth 1 --single-branch --branch "$branch" "$repository" "$source_dir"
fi
tracking_ref="refs/remotes/origin/$branch"
git -C "$source_dir" fetch --no-tags "$repository" "refs/heads/$branch:$tracking_ref"
commit=$(git -C "$source_dir" rev-parse "$tracking_ref")
version=${commit:0:12}
release="$base/releases/$commit"
image="aipartner-beta:$version"

echo "Deploying $branch at $commit"
mkdir -p "$release"
git -C "$source_dir" archive "$commit" | tar --same-permissions -xf - -C "$release"

compose() {
  sudo -n env "BETA_APP_IMAGE=$image" "AUDIO_WORKER_ENV_FILE=$audio_env_file" docker compose --project-name "$project" \
    --env-file "$env_file" --file "$release/infrastructure/docker/compose.beta.yml" "$@"
}

compose config --quiet
docker build --build-arg "UV_CACHE_IMAGE=$cache_image" --tag "$image" \
  --file "$release/infrastructure/docker/Beta.Dockerfile" "$release"

backup=$(mktemp "$base/backups/before-$version-XXXXXXXX.dump")
compose exec -T postgres pg_dump -U companion -Fc companion > "$backup"
compose exec -T postgres pg_restore --list < "$backup" > /dev/null
echo "Database backup verified at $backup"

compose run --rm --no-deps init
compose up -d --no-deps --wait --wait-timeout 180 audio-worker
compose up -d --no-deps --wait --wait-timeout 180 api worker
compose ps api worker audio-worker
compose exec -T api python -c \
  'import json, urllib.request; assert json.load(urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5))["status"] == "ok"'
compose exec -T api python -c \
  'import json, urllib.request; assert json.load(urllib.request.urlopen("http://audio-worker:8100/health", timeout=5))["status"] == "ok"'
echo "UAT deployment completed at $commit"
