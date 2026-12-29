#!/usr/bin/env bash
set -eu
umask 077
here="$(cd -- "$(dirname -- "$0")" && pwd -P)"
python_bin="${UAT_PYTHON:-/opt/dev_env/virtual_env/venv_py312_skip_loading/bin/python}"
exec "$python_bin" -B -u "$here/uat_manager.py" restart
