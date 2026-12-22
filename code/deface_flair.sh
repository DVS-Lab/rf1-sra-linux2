#!/usr/bin/env bash
set -euo pipefail
scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config
export PYDEFACE_CMD SOURCEDATA_EXCLUSIONS_ROOT
python="${RF1_ACQUISITION_PYTHON:-${REPAIR_PYTHON:-${TOOLS_ROOT}/anaconda/tug87422/envs/tedana-26.0.3/bin/python}}"
exec "$python" -B "$scriptdir/deface_flair.py" "$@"
