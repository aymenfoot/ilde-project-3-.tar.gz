#!/usr/bin/env bash
# Optional: fetch official upstream source repositories at pinned versions into
# vendor/ for audit or offline rebuilding. Running ILDE does NOT require this:
# Python packages come from pip and services come from pinned Docker images.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR="${ROOT}/vendor"
mkdir -p "${VENDOR}"

# format: <dir>|<url>|<ref>
COMPONENTS=(
  "searxng|https://github.com/searxng/searxng.git|2026.12.12-24d2ed53d"
  "cdx_toolkit|https://github.com/commoncrawl/cdx_toolkit.git|0.9.39"
  "httpx|https://github.com/projectdiscovery/httpx.git|v1.13.1"
  "scrapling|https://github.com/D4Vinci/Scrapling.git|v0.5.4"
  "stormcrawler|https://github.com/apache/stormcrawler.git|stormcrawler-4.0.0"
  "url-frontier|https://github.com/crawler-commons/url-frontier.git|2.6"
  "trafilatura|https://github.com/adbar/trafilatura.git|v2.4.0"
  "extruct|https://github.com/scrapinghub/extruct.git|v0.18.0"
  "tika|https://github.com/apache/tika.git|4.3.0"
  "nats-server|https://github.com/nats-io/nats-server.git|v2.15.4"
  "lingua-py|https://github.com/pemistahl/lingua-py.git|v2.2.0"
  "flashtext|https://github.com/vi3k6i5/flashtext.git|2.7"
  "fastembed|https://github.com/qdrant/fastembed.git|v0.10.0"
  "rsshub|https://github.com/DIYgod/RSSHub.git|2026-12-16"
  "storm|https://github.com/apache/storm.git|v3.2.0"
)

for entry in "${COMPONENTS[@]}"; do
  IFS='|' read -r name url ref <<< "${entry}"
  dest="${VENDOR}/${name}"
  if [ -d "${dest}/.git" ]; then
    echo "== ${name}: already present, fetching ${ref}"
    git -C "${dest}" fetch --depth 1 origin "${ref}" || true
    git -C "${dest}" checkout -q "${ref}" || echo "WARN: could not checkout ${ref} in ${name}"
  else
    echo "== ${name}: cloning ${url} @ ${ref}"
    git clone --depth 1 --branch "${ref}" "${url}" "${dest}" || {
      echo "WARN: shallow clone at ${ref} failed for ${name}; cloning default branch"
      git clone --depth 1 "${url}" "${dest}" || echo "ERROR: failed to clone ${name}"
    }
  fi
done

echo "Done. Upstream sources and their LICENSE files are in ${VENDOR}/."
echo "Note: OpenSearch, PostgreSQL and Qwen model weights are pulled as Docker images / Hugging Face models."
