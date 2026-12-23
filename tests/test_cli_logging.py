# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import json
import re
import sys
from pathlib import Path

import pytest
from conftest import create_project

from idf_build_apps.app import CMakeApp
from idf_build_apps.constants import BuildStatus
from idf_build_apps.main import main
from idf_build_apps.utils import BuildError
from idf_build_apps.utils import subprocess_run


@pytest.mark.parametrize(
    ('flags', 'discovery', 'debug'),
    [
        ([], True, False),
        (['-v'], True, True),
        (['-vv'], True, True),
        (['-q'], False, False),
        (['-qq'], False, False),
        (['-v', '-q'], True, False),
    ],
)
def test_find_log_levels(flags, discovery, debug, tmp_path, monkeypatch, capsys):
    create_project('example', tmp_path)
    argv = ['idf-build-apps', 'find', '-p', 'example', '--target', 'esp32', '--no-color', *flags]
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 0

    out, err = capsys.readouterr()
    assert '(cmake) App example' in out
    assert 'Searching for apps' not in out
    assert ('Searching for apps by target: esp32' in err) == discovery
    assert bool(re.search(r'Found 1 apps in total in \d+\.\d\ds', err)) == discovery
    assert ('Using default SUPPORTED_TARGETS' in err) == debug


def test_find_json_does_not_mix_with_logs(tmp_path, monkeypatch, capsys):
    create_project('example', tmp_path)
    monkeypatch.setattr(
        sys,
        'argv',
        ['idf-build-apps', 'find', '-p', 'example', '--target', 'esp32', '-o', 'apps', '--output-format', 'json'],
    )
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 0
    out, err = capsys.readouterr()
    assert out == ''
    assert 'Found 1 apps' in err
    assert json.loads(Path('apps').read_text())[0]['app_dir'] == 'example'


def test_completions_prints_only_instructions(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['idf-build-apps', 'completions'])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 0
    out, err = capsys.readouterr()
    assert 'argcomplete' in out
    assert err == ''


@pytest.mark.parametrize('flags', [[], ['-v'], ['-q'], ['-qq'], ['--log-file', 'progress.log']])
def test_build_app_blocks(flags, tmp_path, monkeypatch, capsys):
    for name in ('01[foo]', '02', '03'):
        create_project(name, tmp_path)
    Path('manifest.yml').write_text('"03":\n  disable:\n    - if: IDF_TARGET == "esp32"\n')

    def fake_build(self, **_kwargs):
        if self.app_dir == '02':
            Path(self.build_log_path).write_text('outside tail\n' + 'failure log detail\n' * 25)
            raise BuildError('mock compiler failure')
        subprocess_run(
            [sys.executable, '-c', r'print("\x1b[33mwarning: visible diagnostic\x1b[0m\nwarning: ignored diagnostic")'],
            log_fs=self.build_log_path,
        )
        self.build_status = BuildStatus.SUCCESS

    monkeypatch.setattr(CMakeApp, '_build', fake_build)
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'idf-build-apps',
            'build',
            '-p',
            '01[foo]',
            '02',
            '03',
            '--target',
            'esp32',
            '--keep-going',
            '--include-all-apps',
            '--manifest-files',
            'manifest.yml',
            '--build-log-filename',
            'build.log',
            '--ignore-warning-strs',
            'ignored diagnostic',
            '--modified-components',
            'shared',
            '--deactivate-dependency-driven-build-by-components',
            'shared',
            '--no-color',
            *flags,
        ],
    )
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 1
    out, err = capsys.readouterr()
    assert 'Successfully built the following apps:' in out
    assert 'Failed building the following apps:' in out
    assert 'Disabled the following apps:' in out
    assert '01[foo]' in out
    assert 'warning: visible diagnostic' in out
    assert '\x1b' not in out + err
    if '--log-file' in flags:
        assert err == ''
        err = Path('progress.log').read_text()

    assert re.search(r'ERROR      Last 25 lines from the build log ".*build\.log":', err)
    assert len(re.findall(r'ERROR        failure log detail$', err, re.MULTILINE)) == 25
    assert 'outside tail' not in err
    assert ('WARNING    warning: visible diagnostic' in err) == ('-qq' not in flags)
    assert ('WARNING    Build failed but keep_going=True, continuing with next app' in err) == ('-qq' not in flags)
    assert ('[Ignored warning]' in err) == ('-v' in flags)
    assert ('Writing build log to' in err) == ('-v' in flags)
    assert not re.search(r'INFO\s*$', err, re.MULTILINE)
    if '-q' in flags or '-qq' in flags:
        assert '\n\n' not in err
        assert 'Building app:' not in err
    else:
        assert err.count('\n\n') == 2
        assert re.search(r'\n\n\[[^\]]+\] INFO     \(2/3\) Building app:', err)
        assert re.search(r'INFO       build success \(\d+\.\d\ds, build succeeded with warnings\)', err)
        assert err.count('Build all apps since modified components') == 1
    if '-v' in flags:
        assert err.count('Using default SUPPORTED_TARGETS') == 1
