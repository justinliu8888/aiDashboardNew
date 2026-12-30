#!/bin/bash
set -euo pipefail
umask 077
: "${W:?Set W to the absolute current evidence directory}"
export W
cd -P -- "$(dirname "${BASH_SOURCE[0]}")/.."
zsh real_run_gate.sh check-work
unset PYTEST_ADDOPTS PYTHONOPTIMIZE PYTEST_PLUGINS PYTEST_DISABLE_PLUGIN_AUTOLOAD
unset REPORT_LLM_API_KEY ZHIPU_API_KEY ZHIPUAI_API_KEY
unset OPENAI_API_KEY OPENAI_ADMIN_KEY AZURE_OPENAI_API_KEY OPENAI_BASE_URL REPORT_LLM_BASE_URL REPORT_RENDER_BASE_URL
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export AGENT_IMPL=fake REPORT_TEST_SUPPORT=1 REPORT_IDENTITY_MODE=demo REPORT_FORBID_REAL_MODEL=1
export NO_PROXY=localhost,127.0.0.1,::1
unset NODE_OPTIONS DIAG_BROWSER_DIR
export NODE_OPTIONS="--require=\"$PWD/tests/offline_browser_observe.cjs\""
PY="$PWD/.venv/bin/python"
N=tests/test_display_generation_repair.py
T=tests/test_component222_ring_closure.py
log_command() {
  local dest=$1
  shift
  { printf '%q ' "$@"; printf '\n'; } >> "$dest"
}
gate() {
  local label=$1 out rc=0 seal_rc=0
  shift
  if [ "$CONFIG_ONLY" = 1 ]; then
    out="$CONFIG_DIR/$label"
    mkdir "$out"
  else
    out=$(mktemp -d "$W/$label-XXXXXXXX")
  fi
  mkdir "$out/browser" "$out/tmp"
  if [ "$CONFIG_ONLY" = 0 ]; then zsh real_run_gate.sh stamp-offline "$out"; fi
  local -a settings=(REPORT_ENV_FILE="$out/no.env" REPORT_SESSION_DB_PATH="$out/db.sqlite"
    REPORT_LOG_DIR="$out/logs" REPORT_RENDER_ARTIFACT_DIR="$out/render"
    DISPLAY_TEST_EVIDENCE="$out/browser" TMPDIR="$out/tmp" DIAG_BROWSER_DIR="$out/browser")
  local -a env_cmd=(env AGENT_IMPL=fake REPORT_TEST_SUPPORT=1 REPORT_IDENTITY_MODE=demo
    REPORT_FORBID_REAL_MODEL=1 "NODE_OPTIONS=$NODE_OPTIONS" "${settings[@]}")
  if [ "$CONFIG_ONLY" = 1 ]; then
    local -a collect=("${env_cmd[@]}" "$PY" -B -m pytest --collect-only -q "$@")
    log_command "$out/args.txt" "${collect[@]}"
    "${collect[@]}" > "$out/run.log" 2>&1 || rc=$?
    printf '%s\n' "$rc" > "$out/exit"
    if [ "$rc" -ne 0 ]; then tail -n 20 "$out/run.log" >&2; return "$rc"; fi
    zsh real_run_gate.sh check-offline-config "$label" < "$out/run.log"
    return
  fi
  local -a cmd=("${env_cmd[@]}" "$PY" -B -m pytest -q -rs -W error::pytest.PytestReturnNotNoneWarning
    -W error::pytest.PytestUnraisableExceptionWarning --junitxml="$out/results.xml" "$@")
  log_command "$out/args.txt" "${cmd[@]}"
  "${cmd[@]}" > "$out/run.log" 2>&1 || rc=$?
  printf '%s\n' "$rc" > "$out/exit"
  printf '%s exit=%s evidence=%s\n' "$label" "$rc" "$out"
  tail -n 12 "$out/run.log"
  zsh real_run_gate.sh seal-offline "$out" || seal_rc=$?
  if [ "$rc" -ne 0 ]; then return "$rc"; fi
  if [ "$seal_rc" -ne 0 ]; then return "$seal_rc"; fi
  zsh real_run_gate.sh check-offline-attempt "$out"
}
audit() {
  local out rc=0 seal_rc=0
  out=$(mktemp -d "$W/assertion-audit-XXXXXXXX")
  zsh real_run_gate.sh stamp-offline "$out"
  local -a cmd=("$PY" -B scripts/audit_component222_assertions.py verify --root "$PWD/.."
    --work "$W" --run "$W/mutations" --review "$W/assertion-review.json")
  log_command "$out/args.txt" "${cmd[@]}"
  "${cmd[@]}" > "$out/run.log" 2>&1 || rc=$?
  printf '%s\n' "$rc" > "$out/exit"
  cat "$out/run.log"
  zsh real_run_gate.sh seal-offline "$out" || seal_rc=$?
  if [ "$rc" -ne 0 ]; then return "$rc"; fi
  return "$seal_rc"
}
l1() (
  local out rc=0
  git diff --check
  out=$(mktemp -d "$W/l1-XXXXXXXX")
  mkdir "$out/browser"
  zsh real_run_gate.sh stamp-offline "$out"
  git status --short > "$out/after.txt"
  export REPORT_EVAL_OUTPUT_ROOT="$out" REPORT_ENV_FILE="$out/no.env"
  export REPORT_SESSION_DB_PATH="$out/session.db" REPORT_LOG_DIR="$out/logs"
  export REPORT_RENDER_ARTIFACT_DIR="$out/render" DISPLAY_TEST_EVIDENCE="$out/browser"
  cd ..
  printf 'L1 evidence=%s\n' "$out"
  local -a runner=("$PY" -B 验收测试/run.py)
  log_command "$out/args.txt" "${runner[@]}" validate --strict --layer 1
  "${runner[@]}" validate --strict --layer 1 > "$out/validate.log" 2>&1 || rc=$?
  printf '%s\n' "$rc" > "$out/validate.exit"
  [ "$rc" -eq 0 ] || exit "$rc"
  log_command "$out/args.txt" "${runner[@]}" run --layer 1 --mode fake --suite all
  "${runner[@]}" run --layer 1 --mode fake --suite all > "$out/run.log" 2>&1 || rc=$?
  printf '%s\n' "$rc" > "$out/run.exit"
  shopt -s nullglob
  batches=("$out"/level01_*)
  [ "${#batches[@]}" -eq 1 ] || exit "$((rc == 0 ? 2 : rc))"
  local ledger_rc=0
  log_command "$out/args.txt" "${runner[@]}" ledger --run "${batches[0]}"
  "${runner[@]}" ledger --run "${batches[0]}" > "$out/ledger.log" 2>&1 || ledger_rc=$?
  printf '%s\n' "$ledger_rc" > "$out/ledger.exit"
  local seal_rc=0
  (cd backend && zsh real_run_gate.sh seal-offline "$out") || seal_rc=$?
  [ "$rc" -eq 0 ] || exit "$rc"
  [ "$ledger_rc" -eq 0 ] || exit "$ledger_rc"
  [ "$seal_rc" -eq 0 ] || exit "$seal_rc"
  printf '%s\n' "${batches[0]}" > "$out/l1-path.txt"
  [ ! -L "$W/l1-path.txt" ] || exit 2
  mv -f "$out/l1-path.txt" "$W/l1-path.txt"
)

if [ "${1:-}" = check-config ]; then
  [ "$#" -eq 1 ] || exit 2
  CONFIG_ONLY=1
  CONFIG_DIR=$(mktemp -d "$W/check-config-XXXXXXXX")
  zsh real_run_gate.sh stamp-offline "$CONFIG_DIR"
  set -- four G4 G5 G6 G1plan G1chart G3 G7cli G7fault G2 related convergence
else
  CONFIG_ONLY=0
fi
[ "$#" -gt 0 ] || exit 2
if [ "$1" = focus ]; then
  shift
  [ "$#" -gt 0 ] || exit 2
  gate focus "$@"
  exit
fi
for step in "$@"; do
  case "$step" in
    four) gate four tests/test_chat_streaming.py::test_real_http_delta_arrives_before_final \
      "$T::test_tool_exception_sse_persists_failure" \
      tests/test_component_capability_gaps.py::test_preview_same_component \
      tests/test_component_capability_gaps.py::test_bound_preview_parity ;;
    G4) gate G4 "$T::test_anchor_explicit_evidence" "$T::test_anchor_explicit_evidence_excluded_by_scope" "$N::test_wrong_anchor_reference_and_true_ambiguity" "$N::test_original_1927_five_rows" ;;
    G5) gate G5 "$T::test_plan_resolution_by_dependency" "$T::test_malformed_plan_returns_field_error" "$N::test_unambiguous_plan_only" "$N::test_slot_defaults_both_entries" ;;
    G6) gate G6 "$T::test_repair_path_and_attempt_isolation" "$N::test_repeated_error_preserves_last_valid" "$N::test_local_repair_real_tool_loop" "$N::test_repair_rejects_stale_or_unsafe_changes" ;;
    G1plan) gate G1plan "$T::test_missing_op_cannot_report_full" "$T::test_missing_null_empty_zero_distinct" ;;
    G1chart) gate G1chart "$T::test_ring_pipeline_first_divergence" "$T::test_browser_empty_ring_rejected_then_repaired" "$T::test_valid_empty_and_non_device_series" ;;
    G3) gate G3 "$N::test_declared_outputs_none_projection_survives" "$T::test_tool_exception_sse_persists_failure" "$T::test_review_identity_and_last_valid" tests/test_display_projection_g3.py ;;
    G7cli) zsh -n real_run_gate.sh
      gate G7cli tests/test_real_run_gate.py tests/test_component222_audit_contract.py tests/test_replay_component_protocol.py ;;
    G7fault) gate G7fault "$N::test_oracle_detects_each_visible_fault" tests/test_component222_browser_probe.py ;;
    G2) gate G2 "$N::test_1927_stream_review_reopen_chrome" \
      tests/test_device_status_template_react.py ;;
    related) gate related tests/test_{source_provenance_contract,example_evidence_and_outcome,display_data_plan,component222_sample_integrity,generation_retry_contract,trial_workspace,react_workflow,display_review,chat_streaming,layout_clarification_replay,table_cell_parts}.py ;;
    convergence) gate convergence tests/test_{review_convergence,review_render_evidence,generation_terminal,generation_replay_matrix,component222_browser_probe,display_review,generation_preflight,generation_retry_contract,component_generation_followup,replay_component_protocol,real_run_gate,component222_audit_contract,review_audit}.py \
      tests/test_{structured_requirement_trace,display_metric_contract,omission_quote_patch,agent_tool_receipts,trial_table_pie_repair}.py \
      tests/test_device_status_template_react.py \
      tests/test_{natural_display_measurements,compact_program_review}.py \
      "$T::test_tool_exception_sse_persists_failure" "$N::test_1927_stream_review_reopen_chrome" ;;
    assertion-audit) audit ;;
    l1) l1 ;;
    verify-offline)
      out=$(mktemp -d "$W/verify-offline-XXXXXXXX")
      rc=0
      zsh real_run_gate.sh verify-offline > "$out/verify-offline.log" 2>&1 || rc=$?
      printf '%s\n' "$rc" > "$out/exit"
      printf 'verify-offline exit=%s evidence=%s\n' "$rc" "$out"
      [ "$rc" -eq 0 ] || exit "$rc" ;;
    *) printf 'Unknown offline step: %s\n' "$step" >&2; exit 2 ;;
  esac
done
if [ "$CONFIG_ONLY" = 1 ]; then
  zsh real_run_gate.sh seal-offline "$CONFIG_DIR"
  zsh real_run_gate.sh check-offline-attempt "$CONFIG_DIR"
fi
