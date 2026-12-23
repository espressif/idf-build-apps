# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import io
import logging
import re
import sys

import pytest
from rich import get_console

from idf_build_apps import setup_logging
from idf_build_apps.log import is_colored

LOGGER = logging.getLogger('idf_build_apps.test')


@pytest.mark.parametrize(
    ('options', 'expected'),
    [
        ({}, ['INFO', 'WARNING', 'ERROR']),
        ({'verbose': 1}, ['DEBUG', 'INFO', 'WARNING', 'ERROR']),
        ({'verbose': 2}, ['DEBUG', 'INFO', 'WARNING', 'ERROR']),
        ({'quiet': 1}, ['WARNING', 'ERROR']),
        ({'quiet': 2}, ['ERROR']),
        ({'verbose': -1}, ['WARNING', 'ERROR']),
        ({'verbose': 1, 'quiet': 1}, ['INFO', 'WARNING', 'ERROR']),
    ],
)
def test_log_levels(options, expected, capsys):
    setup_logging(colored=False, **options)
    LOGGER.debug('test message')
    LOGGER.info('test message')
    LOGGER.warning('test message')
    LOGGER.error('test message')
    assert re.findall(r'^\[\d\d:\d\d:\d\d\] ([A-Z]+) +test message$', capsys.readouterr().err, re.MULTILINE) == expected


@pytest.mark.parametrize(
    ('tty', 'env', 'colored', 'expected'),
    [
        (True, {}, True, True),
        (False, {}, True, False),
        (True, {'FORCE_COLOR': '', 'NO_COLOR': ''}, True, True),
        (True, {}, False, False),
        (True, {'NO_COLOR': '1'}, True, False),
        (False, {'FORCE_COLOR': '1'}, True, True),
        (False, {'FORCE_COLOR': '1', 'NO_COLOR': '1'}, True, False),
        (False, {'FORCE_COLOR': '1'}, False, False),
    ],
)
def test_color_and_literal_text(tty, env, colored, expected, monkeypatch):
    for key in ('NO_COLOR', 'FORCE_COLOR'):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('TERM', 'xterm')

    stream = io.StringIO()
    monkeypatch.setattr(stream, 'isatty', lambda: tty)
    monkeypatch.setattr(sys, 'stderr', stream)
    global_console = get_console()
    original_config = (global_console.stderr, global_console.no_color, global_console.soft_wrap)

    setup_logging(colored=colored)
    LOGGER.info('App [bold][foo] 0123456789 %s', 'x' * 140)
    output = stream.getvalue()
    assert is_colored() == expected
    assert ('\x1b' in output) == expected
    assert 'App [bold][foo] 0123456789 ' + 'x' * 140 in output
    assert len(output.splitlines()) == 1
    assert get_console() is global_console
    assert (global_console.stderr, global_console.no_color, global_console.soft_wrap) == original_config


def test_log_file_is_plain_and_closed_on_reconfiguration(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv('FORCE_COLOR', '1')
    path = tmp_path / 'progress.log'
    setup_logging(log_file=str(path))
    with_file = logging.getLogger('idf_build_apps').handlers[0].stream
    LOGGER.info('App [foo]')
    LOGGER.info('', extra={'app_separator': True})
    LOGGER.warning('  \x1b[33mwarning: colored tool output\x1b[0m')
    assert not is_colored()
    assert capsys.readouterr().err == ''

    setup_logging(colored=False)
    assert with_file.closed
    assert re.fullmatch(
        r'\[[^\]]+\] INFO     App \[foo\]\n\n\[[^\]]+\] WARNING    warning: colored tool output\n',
        path.read_text(),
    )
