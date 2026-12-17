# Shared by the installed upgrade, restore and reset commands. Read values
# literally: deployment configuration is data, never shell code.
read_value() {
    local name="$1" file="${2:-${COMPOSE_ENV}}" line
    line="$(grep -m1 -E "^${name}=" "${file}" || true)"
    printf '%s' "${line#*=}"
}

compose() {
    CASH_CONFIG_DIR="${CONFIG_DIR}" "${PROJECT_ROOT}/deploy/compose.sh" "$@"
}

wait_for_health() {
    local attempt
    for ((attempt = 1; attempt <= HEALTH_ATTEMPTS; attempt += 1)); do
        if curl --silent --show-error --fail --max-time 2 "${HEALTH_URL}" >/dev/null 2>&1; then
            if [[ "${1:-}" != worker ]] ||
                    compose exec -T document-worker python -m cash.document_worker health >/dev/null 2>&1; then
                return 0
            fi
        fi
        sleep "${HEALTH_DELAY}"
    done
    return 1
}
