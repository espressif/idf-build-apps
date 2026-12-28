# SPDX-FileCopyrightText: 2023-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0
import os
import re
from pathlib import Path
from typing import Literal

import pytest
from pydantic import ValidationError

from idf_build_apps import AppDeserializer
from idf_build_apps import CMakeApp
from idf_build_apps import MakeApp
from idf_build_apps import setup_logging
from idf_build_apps.constants import BuildStatus
from idf_build_apps.main import json_to_app


@pytest.fixture
def failed_build_output(capsys):
    def run(lines):
        setup_logging(quiet=2, colored=False)
        app = CMakeApp('project', 'esp32', build_log_filename='build.log')
        log_path = Path(app.build_log_path)
        log_path.parent.mkdir(parents=True)
        log_path.write_text('\n'.join(lines) + '\n')
        app.build_status = BuildStatus.FAILED
        app._post_build()
        return [line.partition(' ERROR    ')[2] for line in capsys.readouterr().err.splitlines()]

    return run


@pytest.mark.parametrize(
    ('prefix', 'start', 'end'),
    [
        pytest.param(
            [
                'ERROR: ninja failed with exit code 1',
                '[1/200] Building C object main.c.o',
                '\x1b[31mFAILED: main.c.o\x1b[0m',
                'cc -c main.c',
                'main.c:3:7: error: expected expression',
                '[2/200] Building C object other.c.o',
            ],
            3,
            5,
            id='ninja-failed-job',
        ),
        pytest.param(
            [
                'ERROR: cmake failed with exit code 1',
                '',
                'CMake Error at CMakeLists.txt:5 (message):',
                '  Required component was not found.',
                '-- Configuring incomplete, errors occurred!',
            ],
            3,
            27,
            id='cmake-with-physical-line-numbers',
        ),
        pytest.param(
            [
                '[10/200] Linking firmware.elf',
                'xtensa-esp-elf-gcc main.o -o firmware.elf',
                'ld: main.o: undefined reference to `driver_init`',
                'collect2: error: ld returned 1 exit status',
            ],
            1,
            25,
            id='linker-context',
        ),
        pytest.param(
            [
                '[10/200] Linking firmware.elf',
                'xtensa-esp-elf-gcc main.o -o firmware.elf',
                "ld: region 'iram0_0_seg' overflowed by 120 bytes",
                'collect2: error: ld returned 1 exit status',
            ],
            1,
            25,
            id='linker-region-overflow',
        ),
        pytest.param(
            [
                'Starting tool',
                'Traceback (most recent call last):',
                '  File "idf.py", line 7, in main',
                'ValueError: x',
            ],
            2,
            26,
            id='python-traceback',
        ),
    ],
)
def test_failed_build_prints_root_cause_excerpt(failed_build_output, prefix, start, end):
    lines = prefix + [f'[{index}/200] Building other jobs' for index in range(10, 125)]
    lines += ['ninja: build stopped: subcommand failed.', 'ninja failed with exit code 1']

    header, *excerpt = failed_build_output(lines)
    assert header == f'  Build failure excerpt from "project/build/build.log" (lines {start}-{end} of {len(lines)}):'
    assert excerpt == ['    ' + line.replace('\x1b[31m', '').replace('\x1b[0m', '') for line in lines[start - 1 : end]]
    assert len(excerpt) <= 25


@pytest.mark.parametrize(
    'lines',
    [
        ['main.c:1:2: fatal error: missing header', 'ninja: build stopped'],
        ['Building other targets'] * 30 + ['ninja: error: unable to open build.ninja', 'ninja failed with exit code 1'],
        ['ERROR: 0 errors', 'ERROR: 0 error(s)', 'ERROR: cmake failed with exit code 1']
        + ['Building other targets'] * 30
        + ['-- Configuring incomplete, errors occurred!'],
    ],
    ids=['short-log', 'anchor-in-tail', 'wrappers-and-zero-errors'],
)
def test_failed_build_falls_back_to_last_25_lines(failed_build_output, lines):
    header, *excerpt = failed_build_output(lines)
    assert header == '  Last 25 lines from the build log "project/build/build.log":'
    assert excerpt == ['    ' + line for line in lines[-25:]]


def test_serialization():
    a = CMakeApp('foo', 'bar')
    a_s = a.to_json()

    b = CMakeApp.model_validate_json(a_s)
    assert a == b


def test_deserialization():
    a = CMakeApp('foo', 'bar', size_json_filename='size.json')
    b = MakeApp('foo', 'bar', build_log_filename='build.log')

    assert a != b

    with open('test.txt', 'w') as fw:
        fw.write(a.to_json() + '\n')
        fw.write(b.to_json() + '\n')

    with open('test.txt') as fr:
        a_s = AppDeserializer.from_json(fr.readline())
        b_s = AppDeserializer.from_json(fr.readline())

    assert a == a_s
    assert b == b_s


def test_app_sorting():
    a = CMakeApp('foo', 'esp32')
    b = MakeApp('foo', 'esp32')

    c = CMakeApp('foo', 'esp32', size_json_filename='size.json')
    d = CMakeApp('foo', 'esp32s2')
    e = CMakeApp('foo', 'esp32s2', build_comment='build_comment')

    with pytest.raises(TypeError, match="'<' not supported between instances of 'CMakeApp' and 'MakeApp'"):
        assert a < b

    assert a < c < d
    assert d > c > a

    # __EQ_IGNORE_FIELDS__
    assert d == e
    assert not d < e
    assert not d > e


def test_app_deserializer():
    a = CMakeApp('foo', 'esp32')
    b = MakeApp('foo', 'esp32')

    class CustomApp(CMakeApp):
        build_system: Literal['custom'] = 'custom'  # type: ignore

    c = CustomApp('foo', 'esp32')

    assert json_to_app(a.to_json()) == a
    assert json_to_app(b.to_json()) == b

    with pytest.raises(
        ValidationError,
        match="Input tag 'custom' found using 'build_system' does not match any of the expected tags: 'cmake', 'make'",
    ):
        assert json_to_app(c.to_json()) == c

    assert json_to_app(c.to_json(), extra_classes=[CustomApp]) == c


def test_app_init_from_another():
    a = CMakeApp('foo', 'esp32', build_dir='build_@t_')
    b = CMakeApp.from_another(a, target='esp32c3')

    assert isinstance(b, CMakeApp)
    assert a.target == 'esp32'
    assert b.target == 'esp32c3'
    assert 'build_esp32_' == a.build_dir
    assert 'build_esp32c3_' == b.build_dir


@pytest.mark.parametrize(
    'line',
    [
        'main.c:3:5: warning: unused variable',
        'main.c:3:5: error: expected expression',
        'ld: warning: ignoring duplicate libraries',
        'WARNING: The following Kconfig variables were used in "if" clauses',
        # CMake diagnostic headers, verbatim from CMake 3.30.2, 4.0.3 and 4.5.1
        'CMake Warning:',
        'CMake Warning at CMakeLists.txt:3 (find_package):',
        'CMake Warning at C:/esp/app/CMakeLists.txt:3 (find_package):',
        'CMake Warning (dev) at CMakeLists.txt:4 (add_definitions):',
        'CMake Warning (dev) in CMakeLists.txt:',
        'CMake Deprecation Warning at CMakeLists.txt:5 (cmake_minimum_required):',
        'CMake Warning (deprecated) at managed_components/example__cmp/CMakeLists.txt:1 (cmake_minimum_required):',
        'CMake Error at CMakeLists.txt:10 (message):',
        'CMake Error at CMake Warning/CMakeLists.txt:10 (message):',
        'CMake Warning (author) at CMakeLists.txt:4 (add_definitions):',
        'CMake Warning (deprecated) at CMakeLists.txt:7 (make_directory):',
        'CMake Warning (uninitialized) at CMakeLists.txt:6 (set):',
        'CMake Warning (policy) in CMakeLists.txt:',
        'CMake Warning (unused-cli):',
        'CMake Error:',
        'CMake Error at CMakeLists.txt:DEFERRED:',
        'CMake Error at parse_error.cmake:1:',
        'CMake Error in cmake/helpers:',
        'CMake Error at C:/Program Files (x86)/esp/CMakeLists.txt:12 (idf_component_register):',
        'CMake Warning (dev) in C:/my proj (2)/CMakeLists.txt:',
        'CMake Internal Error (please report a bug) at CMakeLists.txt:1 (foo):',
        'CMake Warning (non-target-directive) at CMakeLists.txt:4 (add_definitions):',
    ],
)
def test_is_error_or_warning(monkeypatch, line):
    monkeypatch.setattr(CMakeApp, 'IGNORE_WARNS_REGEXES', [])

    assert CMakeApp('foo', 'esp32').is_error_or_warning(line) == (True, False)


@pytest.mark.parametrize(
    'line',
    [
        '[12/34] Building C object esp-idf/main/CMakeFiles/__idf_main.dir/main.c.obj',
        '-- Configuring done (0.4s)',
        'This warning is for project developers.  Use -Wno-dev to suppress it.',
        "  uninitialized variable 'UNINIT_VAR'",
        '  CMake Warning text quoted inside a message body',
        'Project build complete. To flash, run:',
        # message(WARNING), message(DEPRECATION) and message(AUTHOR_WARNING) called by project code
        'CMake Warning at tools/cmake/component_validation.cmake:106 (message):',
        'CMake Warning at C:/esp/app/CMakeLists.txt:3 (message):',
        'CMake Deprecation Warning at tools/cmakev2/utilities.cmake:132 (message):',
        'CMake Warning (deprecated) at tools/cmakev2/utilities.cmake:132 (message):',
        'CMake Warning (dev) at CMakeLists.txt:4 (message):',
        'CMake Warning (author) at CMakeLists.txt:4 (message):',
        # message(NOTICE) text and other lines that start like a CMake header but are not one
        'CMake Warning checks enabled for this build',
        'CMake Warning checks:',
        'CMake Warning(dev):',
        'CMake Error at the end:',
        'CMake Warning (dev)',
        'CMake Warning at CMakeLists.txt:7 (message)',
        'CMake Warning (dev) at CMakeLists.txt:4 (message): trailing text',
        'CMake Debug Log at CMakeLists.txt:10 (find_package):',
        'CMake Generate step failed.  Build files cannot be regenerated correctly.',
    ],
)
def test_is_not_error_or_warning(monkeypatch, line):
    monkeypatch.setattr(CMakeApp, 'IGNORE_WARNS_REGEXES', [])

    assert CMakeApp('foo', 'esp32').is_error_or_warning(line) == (False, False)


def test_ignored_cmake_warning(monkeypatch):
    monkeypatch.setattr(
        CMakeApp,
        'IGNORE_WARNS_REGEXES',
        [re.compile(r'CMake Deprecation Warning at main/lib/tinyxml2/CMakeLists\.txt:11 \(cmake_policy\)')],
    )

    app = CMakeApp('foo', 'esp32')
    assert app.is_error_or_warning(
        'CMake Deprecation Warning at main/lib/tinyxml2/CMakeLists.txt:11 (cmake_policy):'
    ) == (
        True,
        True,
    )
    assert app.is_error_or_warning('CMake Warning (deprecated) at CMakeLists.txt:7 (make_directory):') == (True, False)


def test_app_hash():
    a = CMakeApp('foo', 'esp32')
    b = CMakeApp('foo/', 'esp32')
    assert a == b
    assert hash(a) == hash(b)
    assert len(list({a, b})) == 1

    cur_dir = os.getcwd()
    os.chdir(os.path.expanduser('~'))

    try:
        a = CMakeApp('foo', 'esp32')
        b = CMakeApp(os.path.join('~', 'foo'), 'esp32')
        assert a == b
        assert hash(a) == hash(b)
        assert len(list({a, b})) == 1
    finally:
        os.chdir(cur_dir)
