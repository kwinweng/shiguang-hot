import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('options', [[], ['--no-fetch']])
def test_default_refresh_refuses_before_collection_or_candidate_rotation(tmp_path, options):
    tools = tmp_path / 'tools'
    tools.mkdir()
    script = tools / 'rebang_refresh.sh'
    shutil.copy2(Path(__file__).resolve().parents[1] / 'tools' / script.name, script)
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    flock = fake_bin / 'flock'
    flock.write_text('#!/bin/sh\nexit 0\n')
    flock.chmod(0o755)
    python = fake_bin / 'python'
    python.write_text('''#!/bin/sh
printf '%s\n' "$*" >> calls
case "$2" in
    rebang.ingest) printf '{}' > var/rebang/in/ingest.json.tmp ;;
    rebang.site)
        mkdir -p "$6/data"
        printf 'new' > "$6/index.html"
        printf '{}' > "$6/data/meta.json"
        ;;
esac
''')
    python.chmod(0o755)
    for name, content in [('site-v11', 'current'), ('site-v11.prev', 'previous')]:
        (tmp_path / name).mkdir()
        (tmp_path / name / 'index.html').write_text(content)
    env = dict(os.environ, PATH=f'{fake_bin}{os.pathsep}{os.environ["PATH"]}', BOX_PYTHON=str(python))
    env.pop('REBANG_VERIFIED_SEARCH_BASELINE', None)

    result = subprocess.run(['sh', str(script), *options], cwd=tmp_path, env=env,
                            capture_output=True, text=True)

    assert not (tmp_path / 'calls').exists(), result.stdout + result.stderr
    assert result.returncode != 0
    assert 'verified Mini publisher' in result.stderr
    assert not (tmp_path / 'var').exists()
    assert (tmp_path / 'site-v11/index.html').read_text() == 'current'
    assert (tmp_path / 'site-v11.prev/index.html').read_text() == 'previous'
