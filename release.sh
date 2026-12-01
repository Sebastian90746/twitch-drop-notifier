#!/usr/bin/env bash
# Builds and pushes a release: ./release.sh 1.2.3
# Environment: PLATFORMS (default linux/amd64,linux/arm64), BUILDER
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

IMAGE="sebastian90746/twitch-drop-notifier"
SOURCE="https://github.com/Sebastian90746/twitch-drop-notifier"
PLATFORMS="${PLATFORMS:-linux/amd64,linux/arm64}"
BUILDER="${BUILDER:-twitch-drop-notifier-release}"

die() { echo "Error: $*" >&2; exit 1; }

VERSION="${1:-}"
[[ $# -eq 1 && "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
    || die "usage: ./release.sh <major>.<minor>.<patch>"
MAJOR="${BASH_REMATCH[1]}"
MINOR="${BASH_REMATCH[2]}"
TAG="v$VERSION"

[[ "$(git symbolic-ref --quiet --short HEAD)" == "main" ]] || die "not on branch main"
[[ -z "$(git status --porcelain)" ]] || die "working tree is not clean"

REVISION="$(git rev-parse HEAD)"
REMOTE_REVISION="$(git ls-remote origin refs/heads/main | cut -f1)"
[[ -n "$REMOTE_REVISION" ]] || die "could not read main from origin"
[[ "$REVISION" == "$REMOTE_REVISION" ]] || die "main differs from origin/main - push or pull first"

if git rev-parse --quiet --verify "refs/tags/$TAG" >/dev/null; then
    die "tag $TAG already exists locally"
fi
REMOTE_TAG="$(git ls-remote origin "refs/tags/$TAG")"
[[ -z "$REMOTE_TAG" ]] || die "tag $TAG already exists on origin"

# The default docker driver cannot build multi-arch images.
docker buildx inspect "$BUILDER" >/dev/null 2>&1 \
    || docker buildx create --name "$BUILDER" --driver docker-container >/dev/null

# Build from the commit, not the working directory, so ignored files can't leak in.
CONTEXT="$(mktemp -d)"
trap 'rm -rf "$CONTEXT"' EXIT
git archive "$REVISION" | tar -x -C "$CONTEXT"

docker buildx build \
    --builder "$BUILDER" \
    --platform "$PLATFORMS" \
    --pull \
    --tag "$IMAGE:$VERSION" \
    --tag "$IMAGE:$MAJOR.$MINOR" \
    --tag "$IMAGE:$MAJOR" \
    --tag "$IMAGE:latest" \
    --label "org.opencontainers.image.title=twitch-drop-notifier" \
    --label "org.opencontainers.image.version=$VERSION" \
    --label "org.opencontainers.image.revision=$REVISION" \
    --label "org.opencontainers.image.source=$SOURCE" \
    --label "org.opencontainers.image.licenses=MIT" \
    --push \
    "$CONTEXT"

git tag -a "$TAG" -m "Release $VERSION" "$REVISION"
git push origin "refs/tags/$TAG" \
    || die "image pushed, but the git tag was not - retry with: git push origin refs/tags/$TAG"

echo "Released $IMAGE:$VERSION"
