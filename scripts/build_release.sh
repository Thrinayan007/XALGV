#!/usr/bin/env bash
# Build release artefacts.
#   scripts/build_release.sh zip            source zip (no runtime data, no browser profiles, no secrets)
#   scripts/build_release.sh images         build both Docker images
#   scripts/build_release.sh push <ns>      build, tag and push to Docker Hub as <ns>/xalgv-{sandbox,agent}
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"

case "${1:-zip}" in
  zip)
    mkdir -p dist
    OUT="dist/xalgv-${VERSION}.zip"
    rm -f "$OUT"
    zip -r -q "$OUT" . \
      -x '.git/*' '*/__pycache__/*' '*.pyc' '.pytest_cache/*' '.ruff_cache/*' 'dist/*' '.env' \
         'workspace/*' 'data/*' 'traces/*' 'unit_test_output.txt' '*_0.py' \
      -i '*' && zip -q "$OUT" workspace/.gitkeep data/.gitkeep traces/.gitkeep 2>/dev/null || true
    echo "Wrote $OUT"
    ;;
  images)
    docker build -t "xalgv/xalgv-sandbox:${VERSION}" -t xalgv/xalgv-sandbox:latest sandbox
    docker build -t "xalgv/xalgv-agent:${VERSION}" -t xalgv/xalgv-agent:latest .
    ;;
  push)
    NS="${2:?usage: build_release.sh push <dockerhub-namespace>}"
    for image in sandbox agent; do
      context=$([ "$image" = sandbox ] && echo sandbox || echo .)
      docker build -t "$NS/xalgv-$image:$VERSION" -t "$NS/xalgv-$image:latest" "$context"
      docker push "$NS/xalgv-$image:$VERSION"
      docker push "$NS/xalgv-$image:latest"
    done
    ;;
  *) echo "usage: $0 zip|images|push <ns>" >&2; exit 2 ;;
esac
