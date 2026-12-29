#!/usr/bin/env bash
# One command -> unit coverage report + QA handover list (manifest schema 2). Run it from the repo root:
#
#   bash <kit>/scripts/unit-report.sh [solution.sln]
#
# It runs straight from the kit, so the repo does not need its own copy of any script.
#
#   SKIP_TESTS=1     reuse the coverage data of the last run; only redo the scan and the reports
#   BASE=<ref>       also check that every changed, testable line is covered
#   PREVIOUS=<file>  qa-handover.json of the last release (default: newest older local report)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIT="$(cd "$HERE/.." && pwd)"
MANIFEST=".claude/coverage/refs/coverage-manifest.yml"
RUNSETTINGS=".claude/coverage/refs/coverage.runsettings"
OUT="coverage"
REPORT_DIR=".claude/coverage/reports/${REPORT_DATE:-$(date +%F)}"

[[ -f "$MANIFEST" ]] || { echo "No $MANIFEST here. Run this from the repo root." >&2; exit 2; }
[[ -f "$RUNSETTINGS" ]] || RUNSETTINGS="$KIT/templates/coverage.runsettings"

mapfile -t CONFIG < <(python - "$MANIFEST" <<'PY' | tr -d '\r'
import sys, yaml
m = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
s = m.get("scope") or {}
print(m.get("schema_version"))
print(s.get("test_project_exclude") or "")
for p in s.get("vendored_paths") or []:
    print(p)
PY
)
if [[ "${CONFIG[0]}" != "2" ]]; then
  echo "This repo still uses manifest schema ${CONFIG[0]}. Migrate it first (see MIGRATIONS.md, 1.0.0)." >&2
  exit 2
fi
export TEST_PROJECT_EXCLUDE="${TEST_PROJECT_EXCLUDE:-${CONFIG[1]}}"
REPO_NAME="${REPO_NAME:-$(basename -s .git "$(git config --get remote.origin.url || pwd)")}"

if [[ -z "${SKIP_TESTS:-}" ]]; then
  FILE_FILTER="$(python "$HERE/coverage-gate.py" --manifest "$MANIFEST" --print-file-filter --repo-root . --repo-filter "$REPO_NAME")"
  bash "$HERE/run-coverage.sh" "${1:-}" "$OUT" "$RUNSETTINGS" "$FILE_FILTER"
fi

# Built outside the kit folder, because an installed plugin may be read-only. The build runs from the
# scanner's own folder so this repo's global.json and NuGet feeds do not apply to it.
SCANNER="$(pwd -W 2>/dev/null || pwd)/$OUT/scanner"
(cd "$KIT/scanner" && dotnet build UnitScope.csproj -c Release -o "$SCANNER" --nologo -v q) > "$OUT/scanner.log" 2>&1 \
  || { cat "$OUT/scanner.log" >&2; exit 1; }
SKIP=()
for p in "${CONFIG[@]:2}"; do SKIP+=(--skip "$p"); done
dotnet "$SCANNER/unit-scope.dll" --root . --out "$OUT/unit-scope.json" "${SKIP[@]}"

STATUS=0
python "$HERE/unit-report.py" \
  --cobertura "$OUT/html/Cobertura.xml" --scan "$OUT/unit-scope.json" --manifest "$MANIFEST" \
  --test-results-dir "$OUT/results" --out-dir "$REPORT_DIR" --repo-name "$REPO_NAME" \
  --descriptions ".claude/coverage/reports/qa-descriptions.json" \
  --reasons "$OUT/backfill/reasons.json" \
  ${BASE:+--base "$BASE"} ${PREVIOUS:+--previous "$PREVIOUS"} ${GITHUB_STEP_SUMMARY:+--summary "$GITHUB_STEP_SUMMARY"} || STATUS=$?

echo "REPORT_HTML=$REPORT_DIR/REPORT.html"
echo "QA_HANDOVER_HTML=$REPORT_DIR/QA-HANDOVER.html"
echo "GAPS_JSON=$REPORT_DIR/gaps.json"
exit "$STATUS"
