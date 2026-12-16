# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import io
import logging
import re
import sys
import threading

import pytest
from rich import get_console
from rich.highlighter import NullHighlighter

from idf_build_apps.log import create_console
from idf_build_apps.log import format_duration
from idf_build_apps.log import get_rich_log_handler
from idf_build_apps.log import is_colored
from idf_build_apps.log import print_build_summary
from idf_build_apps.log import setup_logging

ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _make_logger() -> logging.Logger:
    return logging.getLogger('idf_build_apps.test_log')


def test_setup_logging_does_not_mutate_global_console():
    global_console = get_console()
    before_stderr = global_console.stderr
    before_no_color = global_console.no_color
    before_soft_wrap = global_console.soft_wrap

    handler = get_rich_log_handler(level=logging.INFO, no_color=True)
    assert handler.console is not global_console
    assert isinstance(handler.highlighter, NullHighlighter)
    assert handler.markup is False
    assert handler.rich_tracebacks is False

    setup_logging(verbose=2, colored=False)
    assert global_console.stderr == before_stderr
    assert global_console.no_color == before_no_color
    assert global_console.soft_wrap == before_soft_wrap


def test_package_logger_propagate_false_and_verbosity_levels(capsys):
    pkg_logger = logging.getLogger('idf_build_apps')
    logger = _make_logger()

    setup_logging(verbose=0)
    assert pkg_logger.propagate is False
    logger.debug('dbg0')
    logger.info('inf0')
    logger.warning('wrn0')
    err0 = capsys.readouterr().err
    assert 'dbg0' not in err0
    assert 'inf0' not in err0
    assert 'wrn0' in err0

    setup_logging(verbose=1)
    logger.debug('dbg1')
    logger.info('inf1')
    logger.warning('wrn1')
    err1 = capsys.readouterr().err
    assert 'dbg1' not in err1
    assert 'inf1' in err1
    assert 'wrn1' in err1

    setup_logging(verbose=2)
    logger.debug('dbg2')
    logger.info('inf2')
    err2 = capsys.readouterr().err
    assert 'dbg2' in err2
    assert 'inf2' in err2


def test_tty_vs_nontty_and_no_color_and_env(monkeypatch, capsys):
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    logger = _make_logger()

    # Non-TTY (capsys) strips ANSI escapes
    setup_logging(verbose=1, colored=True)
    logger.info('Found 3 apps in 0.10s')
    nontty_err = capsys.readouterr().err
    assert 'Found 3 apps in 0.10s' in nontty_err
    assert '\x1b[' not in nontty_err

    # TTY emits ANSI escapes when colored=True and NO_COLOR is unset
    tty_err = _FakeTTY()
    with monkeypatch.context() as m:
        m.setattr(sys, 'stderr', tty_err)
        setup_logging(verbose=1, colored=True)
        assert is_colored() is True
        logger.info('(1/3) Building app: foo')
        logger.info('build success')
        logger.warning('careful')
    assert '\x1b[' in tty_err.getvalue()
    assert ANSI_RE.sub('', tty_err.getvalue()).count('\n') == 3

    # TTY with colored=False strips all ANSI escapes (including bold/dim)
    tty_no_color = _FakeTTY()
    with monkeypatch.context() as m:
        m.setattr(sys, 'stderr', tty_no_color)
        setup_logging(verbose=1, colored=False)
        assert is_colored() is False
        logger.info('build success')
        logger.critical('fatal error')
    assert '\x1b[' not in tty_no_color.getvalue()
    assert 'build success' in tty_no_color.getvalue()
    assert 'fatal error' in tty_no_color.getvalue()

    # TTY with NO_COLOR env var strips all ANSI escapes even when colored=True
    tty_env_no_color = _FakeTTY()
    with monkeypatch.context() as m:
        m.setenv('NO_COLOR', '1')
        m.setattr(sys, 'stderr', tty_env_no_color)
        setup_logging(verbose=1, colored=True)
        assert is_colored() is False
        logger.info('build failed')
        logger.error('something broke')
    assert '\x1b[' not in tty_env_no_color.getvalue()
    assert 'build failed' in tty_env_no_color.getvalue()
    assert 'something broke' in tty_env_no_color.getvalue()


def test_null_highlighter_keywords_and_markup_safety(monkeypatch):
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    logger = _make_logger()
    tty_err = _FakeTTY()

    with monkeypatch.context() as m:
        m.setattr(sys, 'stderr', tty_err)
        setup_logging(verbose=1, colored=True)
        logger.info('Using default SUPPORTED_TARGETS: [esp32, esp32s2]')
        logger.info('[Ignored warning] array[0] [bold red]raw[/bold red]')
        logger.warning('[12/34] CMake path [foo/bar]')

    raw = tty_err.getvalue()
    plain = ANSI_RE.sub('', raw)

    # SUPPORTED_TARGETS must never be split by RichHandler.KEYWORDS ('GET')
    assert 'SUPPORTED_TARGETS' in raw
    assert 'Using default SUPPORTED_TARGETS: [esp32, esp32s2]' in plain
    assert '[Ignored warning] array[0] [bold red]raw[/bold red]' in plain
    assert '[12/34] CMake path [foo/bar]' in plain


def test_long_log_line_no_wrap(monkeypatch, capsys):
    monkeypatch.setenv('COLUMNS', '80')
    setup_logging(verbose=1, colored=False)
    logger = _make_logger()
    long_path = '/'.join(['component_segment'] * 16)
    logger.warning('Folder "%s" does not exist in manifest', long_path)

    err = capsys.readouterr().err
    lines = err.splitlines()
    assert len(lines) == 1
    assert long_path in lines[0]


def test_contextual_styling_preserves_plain_text(monkeypatch):
    monkeypatch.setenv('TERM', 'xterm-256color')
    monkeypatch.delenv('NO_COLOR', raising=False)
    logger = _make_logger()
    tty_err = _FakeTTY()

    messages = [
        (logging.DEBUG, '=> Skipping /tmp/foo (excluded)'),
        (logging.INFO, 'Searching for apps by target: esp32'),
        (logging.INFO, '(2/10) Building app: (cmake) App /a/b, target esp32'),
        (logging.INFO, 'build success (build succeeded with warnings)'),
        (logging.INFO, 'skipped (skipped in 0.00s)'),
        (logging.INFO, 'build failed (exit code 1)'),
        (logging.INFO, 'disabled (Disabled by manifest rule)'),
        (logging.INFO, '[Ignored warning] unused variable x'),
        (logging.ERROR, 'Last 25 lines from the build log "/tmp/build.log":'),
    ]

    with monkeypatch.context() as m:
        m.setattr(sys, 'stderr', tty_err)
        setup_logging(verbose=2, colored=True)
        for lvl, msg in messages:
            logger.log(lvl, msg)

    plain = ANSI_RE.sub('', tty_err.getvalue())
    for _, msg in messages:
        assert msg in plain


def test_log_file_formatter_and_handler_cleanup(tmp_path):
    log_path_1 = tmp_path / 'first.log'
    log_path_2 = tmp_path / 'second.log'
    pkg_logger = logging.getLogger('idf_build_apps')
    logger = _make_logger()

    setup_logging(verbose=1, log_file=str(log_path_1))
    assert len(pkg_logger.handlers) == 1
    first_handler = pkg_logger.handlers[0]
    assert isinstance(first_handler, logging.FileHandler)
    first_stream = first_handler.stream

    logger.debug('hidden debug')
    logger.info('first info [raw]')
    logger.warning('first warn')

    # Replacing handler must close previous FileHandler
    setup_logging(verbose=2, log_file=str(log_path_2))
    assert first_stream.closed is True
    assert first_handler.stream is None
    assert len(pkg_logger.handlers) == 1
    second_handler = pkg_logger.handlers[0]
    second_stream = second_handler.stream

    logger.debug('second debug')
    logger.error('second error')

    # Restore stream handler so second_handler closes cleanly
    setup_logging(verbose=1)
    assert second_stream.closed is True
    assert second_handler.stream is None

    first_lines = log_path_1.read_text(encoding='utf-8').splitlines()
    assert len(first_lines) == 2
    assert re.match(r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] INFO\s+first info \[raw\]$', first_lines[0])
    assert re.match(r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] WARNING\s+first warn$', first_lines[1])

    second_lines = log_path_2.read_text(encoding='utf-8').splitlines()
    assert len(second_lines) == 2
    assert re.match(r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] DEBUG\s+second debug$', second_lines[0])
    assert re.match(r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ERROR\s+second error$', second_lines[1])


@pytest.mark.parametrize(
    'seconds, expected',
    [
        (-1.0, '0.00s'),
        (0.0, '0.00s'),
        (0.000233, '0.00s'),
        (1.244, '1.24s'),
        (59.99, '59.99s'),
        (59.999, '1m 0s'),
        (72.4, '1m 12s'),
        (3665.0, '1h 1m 5s'),
    ],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


def test_print_build_summary(monkeypatch, capsys):
    monkeypatch.setenv('COLUMNS', '80')

    # Empty lists produce no output
    print_build_summary([], [], [], [], colored=False)
    assert capsys.readouterr().out == ''

    long_path = '/'.join(['very_long_app_dir'] * 12)
    built = [f'(cmake) App {long_path}/app1, target esp32, build success in 1.2s']
    skipped = ['(cmake) App app2, target esp32s2, skipped in 0.00s: [cached]']
    failed = ['(cmake) App app3, target esp32c3, build failed in 0.5s: [red]err[/red]']
    disabled = ['(cmake) App app4, target esp32, disabled in 0.00s: Disabled by manifest rule: IDF_TARGET == "esp32"']

    print_build_summary(built, skipped, failed, disabled, colored=False)
    out = capsys.readouterr().out
    assert '\x1b[' not in out
    assert 'Successfully built the following apps (1):' in out
    assert 'Skipped building the following apps (1):' in out
    assert 'Failed building the following apps (1):' in out
    assert 'Disabled the following apps (1):' in out
    assert f'  {built[0]}' in out.splitlines()
    assert f'  {skipped[0]}' in out.splitlines()
    assert f'  {failed[0]}' in out.splitlines()
    assert f'  {disabled[0]}' in out.splitlines()

    # Respect NO_COLOR even on a TTY
    tty_out = _FakeTTY()
    with monkeypatch.context() as m:
        m.setenv('TERM', 'xterm-256color')
        m.setenv('NO_COLOR', '1')
        m.setattr(sys, 'stdout', tty_out)
        print_build_summary(built, [], [], [], colored=True)
    assert '\x1b[' not in tty_out.getvalue()
    assert 'Successfully built the following apps (1):' in tty_out.getvalue()


def test_create_console_no_color_and_env(monkeypatch):
    monkeypatch.delenv('NO_COLOR', raising=False)
    c1 = create_console(stderr=True, no_color=False)
    assert c1.stderr is True
    assert c1.soft_wrap is True
    assert c1.no_color is False

    c2 = create_console(stderr=False, no_color=True)
    assert c2.stderr is False
    assert c2.no_color is True

    monkeypatch.setenv('NO_COLOR', '1')
    c3 = create_console(stderr=True, no_color=False)
    assert c3.no_color is True


def test_multithread_logging_safety(tmp_path):
    log_path = tmp_path / 'threaded.log'
    setup_logging(verbose=2, log_file=str(log_path))
    logger = _make_logger()
    errors = []

    def worker(tid: int) -> None:
        try:
            for idx in range(50):
                logger.info('thread-%d-msg-%d [tag]', tid, idx)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(tid,)) for tid in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    setup_logging(verbose=1)
    assert not errors
    lines = log_path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 400
    pattern = re.compile(r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] INFO\s+thread-\d+-msg-\d+ \[tag\]$')
    assert all(pattern.match(line) for line in lines)
