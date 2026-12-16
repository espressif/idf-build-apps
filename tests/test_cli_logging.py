# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import io
import json
import re
import sys
from textwrap import dedent
from typing import Literal

import pytest
from conftest import create_project

from idf_build_apps import build_apps
from idf_build_apps.app import App
from idf_build_apps.args import BuildArguments
from idf_build_apps.constants import SUPPORTED_TARGETS
from idf_build_apps.constants import BuildStatus
from idf_build_apps.main import main

ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_find_cli_stdout_purity_and_discovery_summary(tmp_path, monkeypatch, capsys):
    create_project('app_a', tmp_path)
    create_project('app_b', tmp_path)

    # Default stdout mode with -v: stdout must only contain app strings, summary on stderr
    with pytest.raises(SystemExit) as exc:
        with monkeypatch.context() as m:
            m.setattr(
                sys,
                'argv',
                [
                    'idf-build-apps',
                    'find',
                    '-p',
                    str(tmp_path),
                    '--recursive',
                    '--target',
                    'esp32',
                    '-v',
                ],
            )
            main()
    assert exc.value.code == 0

    out, err = capsys.readouterr()
    out_lines = out.splitlines()
    assert len(out_lines) == 2
    assert all(line.startswith('(cmake) App ') for line in out_lines)
    assert '\x1b[' not in out
    assert 'Searching for apps by target: esp32' in err
    assert re.search(r'Found 2 apps \(target: esp32\) in \d+\.\d+s', err)

    # JSON output file mode with target='all' and -v: stdout must be empty
    json_out = tmp_path / 'found.json'
    with pytest.raises(SystemExit) as exc:
        with monkeypatch.context() as m:
            m.setattr(
                sys,
                'argv',
                [
                    'idf-build-apps',
                    'find',
                    '-p',
                    str(tmp_path),
                    '--recursive',
                    '--target',
                    'all',
                    '--output',
                    str(json_out),
                    '-v',
                ],
            )
            main()
    assert exc.value.code == 0

    out_json, err_json = capsys.readouterr()
    assert out_json == ''
    loaded = json.loads(json_out.read_text(encoding='utf-8'))
    assert len(loaded) == 2 * len(SUPPORTED_TARGETS)
    assert 'Searching for apps by default build targets:' in err_json
    assert re.search(rf'Found {2 * len(SUPPORTED_TARGETS)} apps \({len(SUPPORTED_TARGETS)} targets\) in ', err_json)


def test_build_cli_single_init_no_duplicate_targets_or_manifest_warnings(tmp_path, monkeypatch, capsys):
    create_project('app_ok', tmp_path)

    manifest = tmp_path / 'manifest.yml'
    manifest.write_text(
        dedent("""\
        app_ok:
          enable:
            - if: IDF_TARGET == "esp32"
        missing_app_folder:
          enable:
            - if: IDF_TARGET == "esp32"
        """),
        encoding='utf-8',
    )

    with monkeypatch.context() as m:
        m.setattr(
            sys,
            'argv',
            [
                'idf-build-apps',
                'build',
                '-p',
                str(tmp_path),
                '--recursive',
                '--target',
                'all',
                '--manifest-files',
                str(manifest),
                '--dry-run',
                '-vv',
            ],
        )
        main()

    _, err = capsys.readouterr()
    assert err.count('Using default SUPPORTED_TARGETS:') == 1
    assert err.count(f'Loading manifest file {manifest}') == 1
    assert err.count('does not exist') == 1


def test_build_api_single_init_and_dep_deactivation_logged_once(tmp_path, capsys):
    create_project('app_ok', tmp_path)

    ret = build_apps(
        paths=[str(tmp_path)],
        recursive=True,
        target='esp32',
        dry_run=True,
        verbose=1,
        modified_components=['esp_wifi'],
        deactivate_dependency_driven_build_by_components=['esp_wifi'],
    )
    assert ret == 0

    _, err = capsys.readouterr()
    assert err.count('Using default SUPPORTED_TARGETS:') == 1
    assert err.count('Build all apps since modified components esp_wifi matches ignored components esp_wifi') == 1


def test_build_cli_include_all_apps_discovers_disabled_and_skipped(tmp_path, monkeypatch, capsys):
    create_project('app_all', tmp_path)

    manifest = tmp_path / 'manifest.yml'
    manifest.write_text(
        dedent("""\
        app_all:
          disable:
            - if: IDF_TARGET == "esp32"
          depends_components:
            - some_unrelated_component
        """),
        encoding='utf-8',
    )

    with monkeypatch.context() as m:
        m.setattr(
            sys,
            'argv',
            [
                'idf-build-apps',
                'build',
                '-p',
                str(tmp_path / 'app_all'),
                '--manifest-files',
                str(manifest),
                '--modified-components',
                'esp_wifi',
                '--include-all-apps',
                '--dry-run',
                '--no-color',
            ],
        )
        main()

    out, err = capsys.readouterr()
    assert err == ''
    assert 'Disabled the following apps (1):' in out
    assert f'Skipped building the following apps ({len(SUPPORTED_TARGETS) - 1}):' in out
    assert 'Disabled by manifest rule: IDF_TARGET == "esp32"' in out
    assert 'current build does not modify any components or files required by this app' in out


def test_build_apps_zero_blank_info_lines_and_outcome_formatting(tmp_path, capsys):
    create_project('app_one', tmp_path)
    create_project('app_two', tmp_path)

    log_file = tmp_path / 'build.log'
    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            sys,
            'argv',
            [
                'idf-build-apps',
                'build',
                '-p',
                str(tmp_path),
                '--recursive',
                '--target',
                'esp32',
                '--dry-run',
                '--log-file',
                str(log_file),
                '-v',
            ],
        )
        main()

    # Check file logs: zero blank INFO lines and clean progress + status lines
    lines = log_file.read_text(encoding='utf-8').splitlines()
    assert lines
    assert not any(re.match(r'^.*INFO\s*$', line) for line in lines)
    assert any('(1/2) Building app:' in line for line in lines)
    assert any('(2/2) Building app:' in line for line in lines)
    assert sum('skipped (dry run)' in line for line in lines) == 2

    # Also test stderr StreamHandler path for SUCCESS / WARNING / FAILED / SKIPPED / DISABLED
    class MixedStatusApp(App):
        build_system: Literal['mixed'] = 'mixed'  # type: ignore

        def build(self, *args, **kwargs):
            if self.app_dir.endswith('success_plain'):
                self.build_status = BuildStatus.SUCCESS
                self._build_duration = 1.25
            elif self.app_dir.endswith('success_warn'):
                self.build_status = BuildStatus.SUCCESS
                self.build_comment = 'build succeeded with warnings'
                self._build_duration = 2.5
            elif self.app_dir.endswith('failed_app'):
                self.build_status = BuildStatus.FAILED
                self.build_comment = 'exit code 2 [err]'
                self._build_duration = 0.5
            elif self.app_dir.endswith('skipped_app'):
                self.build_status = BuildStatus.SKIPPED
                self.build_comment = 'dry run'
            else:
                self.build_status = BuildStatus.DISABLED
                self.build_comment = 'Disabled by rule'

    apps = [
        MixedStatusApp(str(tmp_path / 'success_plain'), 'esp32'),
        MixedStatusApp(str(tmp_path / 'success_warn'), 'esp32'),
        MixedStatusApp(str(tmp_path / 'failed_app'), 'esp32'),
        MixedStatusApp(str(tmp_path / 'skipped_app'), 'esp32'),
        MixedStatusApp(str(tmp_path / 'disabled_app'), 'esp32'),
    ]
    ret = build_apps(apps, build_arguments=BuildArguments(verbose=1, keep_going=True, no_color=True))
    assert ret == 1

    _, err = capsys.readouterr()
    err_lines = err.splitlines()
    assert not any(re.match(r'^.*INFO\s*$', line) for line in err_lines)
    assert any('build success (1.25s)' in line for line in err_lines)
    assert any('build success (2.50s, build succeeded with warnings)' in line for line in err_lines)
    assert any('build failed (0.50s, exit code 2 [err])' in line for line in err_lines)
    assert any('skipped (dry run)' in line for line in err_lines)
    assert any('disabled (Disabled by rule)' in line for line in err_lines)


def test_build_cli_summary_counts_markup_safety_and_color_modes(tmp_path, monkeypatch, capsys):
    # Path containing square brackets must not be parsed as Rich markup
    bracket_dir = tmp_path / 'app_[v1]'
    bracket_dir.mkdir()
    (bracket_dir / 'main').mkdir()
    (bracket_dir / 'main' / 'main.c').write_text('void app_main(void) {}', encoding='utf-8')

    # Custom build system module emitting mixed statuses + [bracket] comments
    custom_mod = tmp_path / 'custom_summary_app.py'
    custom_mod.write_text(
        dedent("""\
        from typing import Literal
        from idf_build_apps import App
        from idf_build_apps.constants import BuildStatus

        class CustomSummaryApp(App):
            build_system: Literal['custom_summary'] = 'custom_summary'

            @property
            def supported_targets(self):
                return ['esp32', 'esp32s2']

            @classmethod
            def is_app(cls, path: str) -> bool:
                return path.endswith('app_[v1]')

            def build(self, *args, **kwargs):
                if self.target == 'esp32':
                    self.build_status = BuildStatus.SUCCESS
                    self._build_duration = 1.0
                else:
                    self.build_status = BuildStatus.FAILED
                    self.build_comment = '[bold red]simulated[/bold red] failure'
                    self._build_duration = 0.25
        """),
        encoding='utf-8',
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    # 1. --no-color with failure -> exit code 1, counts, literal [brackets], no ANSI
    with pytest.raises(SystemExit) as exc:
        with monkeypatch.context() as m:
            m.setattr(
                sys,
                'argv',
                [
                    'idf-build-apps',
                    'build',
                    '-p',
                    str(bracket_dir),
                    '--target',
                    'all',
                    '--build-system',
                    'custom_summary_app:CustomSummaryApp',
                    '--keep-going',
                    '--no-color',
                ],
            )
            main()
    assert exc.value.code == 1

    out, err = capsys.readouterr()
    assert 'Build failed but keep_going=True, continuing with next app' in err
    assert '\x1b[' not in err
    assert '\x1b[' not in out
    assert 'Successfully built the following apps (1):' in out
    assert 'Failed building the following apps (1):' in out
    assert 'Skipped building the following apps' not in out
    assert 'Disabled the following apps' not in out
    assert 'app_[v1]' in out
    assert '[bold red]simulated[/bold red] failure' in out

    # 2. NO_COLOR env var on TTY suppresses ANSI escapes in summary as well
    tty_out_no_color = _FakeTTY()
    with monkeypatch.context() as m:
        m.setenv('TERM', 'xterm-256color')
        m.setenv('NO_COLOR', '1')
        m.setattr(sys, 'stdout', tty_out_no_color)
        m.setattr(
            sys,
            'argv',
            [
                'idf-build-apps',
                'build',
                '-p',
                str(bracket_dir),
                '--target',
                'esp32',
                '--build-system',
                'custom_summary_app:CustomSummaryApp',
            ],
        )
        main()
    no_color_val = tty_out_no_color.getvalue()
    assert '\x1b[' not in no_color_val
    assert 'Successfully built the following apps (1):' in no_color_val
    assert 'app_[v1]' in no_color_val

    # 3. Colored TTY output emits ANSI escapes while preserving plain text
    tty_out_color = _FakeTTY()
    with monkeypatch.context() as m:
        m.setenv('TERM', 'xterm-256color')
        m.delenv('NO_COLOR', raising=False)
        m.setattr(sys, 'stdout', tty_out_color)
        m.setattr(
            sys,
            'argv',
            [
                'idf-build-apps',
                'build',
                '-p',
                str(bracket_dir),
                '--target',
                'esp32',
                '--build-system',
                'custom_summary_app:CustomSummaryApp',
            ],
        )
        main()
    color_val = tty_out_color.getvalue()
    assert '\x1b[' in color_val
    assert 'Successfully built the following apps (1):' in ANSI_RE.sub('', color_val)
