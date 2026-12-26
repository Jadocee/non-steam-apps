#!/usr/bin/env bash
# The static checks CI runs: ShellCheck on every shell script, and pyflakes on the Python, the artwork tool included.
# The tests import _paths only to find the package, so pyflakes' note on that is left out.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

mapfile -t scripts < <(grep -rIlE '^#!.*\b(ba)?sh$' install.sh uninstall.sh src tests)
shellcheck -x -P SCRIPTDIR "${scripts[@]}"
echo "ShellCheck: no findings in ${#scripts[@]} scripts"

report=$(python3 -m pyflakes src tests tools 2>&1 | grep -v "'_paths' imported but unused" || true)
if [ -n "$report" ]; then
    printf '%s\n' "$report"
    exit 1
fi
echo "pyflakes: no findings"
