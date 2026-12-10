#!/usr/bin/env bash
# Publish this source code to a repository belonging to the authenticated GitHub user.
# Usage: bash publish-to-github.command --public [optional-repository-name]
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$(dirname "$0")"

if [[ "${1:-}" != "--public" && "${1:-}" != "--private" ]]; then
  echo "Usage: bash publish-to-github.command --public [repository-name]"
  echo "       bash publish-to-github.command --private [repository-name]"
  echo "Visibility must be explicitly selected. This publishes SOURCE CODE, not your local data."
  exit 2
fi
VISIBILITY="$1"
REPO="${2:-github-workdesk}"
if [[ $# -gt 2 || ! "$REPO" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}$ || "$REPO" == .* ]]; then
  echo "Invalid repository name."
  exit 2
fi
for exe in git gh; do
  if ! command -v "$exe" >/dev/null 2>&1; then
    echo "Missing '$exe'. Install Git and GitHub CLI: https://cli.github.com/"
    exit 1
  fi
done
if ! gh auth status --hostname github.com >/dev/null 2>&1; then
  echo "Run 'gh auth login' first."
  exit 1
fi
OWNER="$(gh api user --jq '.login')"
FULL_REPO="$OWNER/$REPO"
if [[ -z "$OWNER" ]]; then echo 'Cannot detect GitHub login.'; exit 1; fi

# Refuse reusing an existing folder with unrelated Git state.
if [[ -d .git ]] && git remote get-url origin >/dev/null 2>&1; then
  echo "A Git origin already exists. Review the destination and push manually."
  exit 1
fi
if gh repo view "$FULL_REPO" --json nameWithOwner >/dev/null 2>&1; then
  echo "Repository https://github.com/$FULL_REPO already exists. Nothing pushed."
  exit 1
fi

echo ""
echo "Publishing source code to: https://github.com/$FULL_REPO"
echo "Repository visibility: ${VISIBILITY#--}"
echo "Only explicitly listed source files will be staged."
echo "No local database, tokens, exports, backups, or activity logs will be included."
echo ""
if [[ "$VISIBILITY" == '--public' ]]; then
  printf 'Type PUBLIC to confirm that this source code may be seen by everyone: '
  read -r confirmation
  if [[ "$confirmation" != 'PUBLIC' ]]; then echo 'Cancelled.'; exit 1; fi
fi

if [[ ! -d .git ]]; then git init -b main; fi
if ! git config user.name >/dev/null; then git config user.name "$OWNER"; fi
if ! git config user.email >/dev/null; then
  USER_ID="$(gh api user --jq '.id')"
  git config user.email "${USER_ID}+${OWNER}@users.noreply.github.com"
fi

SOURCE_FILES=(
  .dockerignore
  .env.example
  .github/dependabot.yml
  .github/workflows/codeql.yml
  .github/workflows/linux.yml
  .github/workflows/local-smoke.yml
  .github/workflows/macos.yml
  .github/workflows/tests.yml
  .github/workflows/windows.yml
  .gitignore
  CONTRIBUTING.md
  Dockerfile
  HOSTING.md
  LICENSE
  PHONE_ACCESS.md
  README.md
  ROADMAP.md
  SECURITY.md
  app.py
  cloud.py
  docs/dashboard-demo.png
  docs/user-guide.md
  macos/NotificationPanel.swift
  publish-to-github.command
  render.yaml
  requirements-ai.txt
  requirements-cloud.txt
  scripts/generate-app-icons.py
  scripts/generate-workspace-time-zones.py
  src/workdesk/__init__.py
  src/workdesk/ai/__init__.py
  src/workdesk/ai/assistant.py
  src/workdesk/ai/chat_lookup.py
  src/workdesk/ai/voice_dictation.py
  src/workdesk/ai/work_profile.py
  src/workdesk/ai/work_report.py
  src/workdesk/app.py
  src/workdesk/github/__init__.py
  src/workdesk/github/contributions.py
  src/workdesk/github/pr_dependencies.py
  src/workdesk/github/pr_readiness.py
  src/workdesk/github/rate_limit.py
  src/workdesk/github/sync_diagnostics.py
  src/workdesk/hosting/__init__.py
  src/workdesk/hosting/cloud.py
  src/workdesk/hosting/cloud_identity.py
  src/workdesk/hosting/cloud_push.py
  src/workdesk/hosting/container_start.py
  src/workdesk/hosting/phone_access.py
  src/workdesk/http_safety.py
  src/workdesk/notifications/__init__.py
  src/workdesk/notifications/actors.py
  src/workdesk/notifications/mac_alerts.py
  src/workdesk/notifications/service.py
  src/workdesk/workspace/__init__.py
  src/workdesk/workspace/local_backups.py
  src/workdesk/workspace/view_filters.py
  src/workdesk/workspace/work_item_links.py
  src/workdesk/zulip/__init__.py
  src/workdesk/zulip/reader.py
  src/workdesk/zulip/search.py
  start.command
  static/ai-assistant.css
  static/ai-assistant.js
  static/ai-context.js
  static/ai-markdown.js
  static/ai-sign-in.html
  static/ai-voice-worklet.js
  static/ai-voice.js
  static/app.js
  static/contributions.js
  static/daily-work.js
  static/icon-192.png
  static/icon-512.png
  static/index.html
  static/local-data.js
  static/login.html
  static/manifest.webmanifest
  static/mobile.css
  static/mobile.js
  static/offline.html
  static/phone-access.js
  static/pr-readiness.js
  static/styles.css
  static/sw.js
  static/sync-status.js
  static/time-zone-cities.js
  static/time-zone.js
  static/vendor/markdown-it.LICENSE
  static/vendor/markdown-it.min.js
  static/view-filters.js
  static/work-items.js
  static/zulip.js
  tests/smoke_local.py
  tests/test_ai_assistant.py
  tests/test_ai_assistant_ui.js
  tests/test_ai_voice_ui.js
  tests/test_app.py
  tests/test_cloud.py
  tests/test_contributions.py
  tests/test_contributions_ui.js
  tests/test_daily_work_ui.js
  tests/test_local_backups.py
  tests/test_local_data_ui.js
  tests/test_mobile_ui.js
  tests/test_notifications.py
  tests/test_phone_access.py
  tests/test_phone_access_ui.js
  tests/test_pr_dependencies.py
  tests/test_pr_readiness.py
  tests/test_sync_diagnostics.py
  tests/test_sync_status_ui.js
  tests/test_view_filters.py
  tests/test_voice_dictation.py
  tests/test_work_item_links.py
  tests/test_work_items_ui.js
)
git add -- "${SOURCE_FILES[@]}"

# Confirm unexpected files have not been staged by a pre-existing Git repo.
EXPECTED=$(mktemp)
ACTUAL=$(mktemp)
trap 'rm -f "$EXPECTED" "$ACTUAL"' EXIT
printf '%s\n' "${SOURCE_FILES[@]}" | sort > "$EXPECTED"
git diff --cached --name-only | sort > "$ACTUAL"
if grep -q '^$' "$ACTUAL"; then echo 'Unexpected empty file path.'; exit 1; fi
if [[ -n "$(comm -13 "$EXPECTED" "$ACTUAL")" ]]; then
  echo 'STOP: Unexpected staged files. Review with: git diff --cached --name-only'
  exit 1
fi
if ! git diff --cached --quiet; then git commit -m 'Initial public release: GitHub Workdesk'; fi

gh repo create "$FULL_REPO" "$VISIBILITY" \
  --description "Local-first GitHub PR, review, issue and task dashboard" \
  --source . --remote origin --push
printf '\nPublished: https://github.com/%s\n' "$FULL_REPO"
