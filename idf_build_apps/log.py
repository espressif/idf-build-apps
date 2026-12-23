# SPDX-FileCopyrightText: 2023-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re
import sys
import typing as t

from rich.console import Console
from rich.highlighter import NullHighlighter
from rich.text import Text

from .constants import BuildStatus

if t.TYPE_CHECKING:
    import idf_build_apps.app

_LEVEL_STYLES = {
    'DEBUG': 'dim cyan',
    'INFO': 'green',
    'WARNING': 'yellow',
    'ERROR': 'bold red',
    'CRITICAL': 'bold red',
}
_ANSI_ESCAPE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[@-Z\\-_])|[\x1b\x9b\x9d]')


def create_console(stderr: bool = True, no_color: bool = False) -> Console:
    no_color = no_color or bool(os.environ.get('NO_COLOR'))
    force_color = not no_color and bool(os.environ.get('FORCE_COLOR'))
    is_tty = (sys.stderr if stderr else sys.stdout).isatty()
    return Console(
        stderr=stderr,
        no_color=no_color,
        force_terminal=not no_color and (force_color or is_tty),
        color_system='standard' if force_color else None if no_color else 'auto',
        highlighter=NullHighlighter(),
        markup=False,
        highlight=False,
    )


class _LogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        if getattr(record, 'app_separator', False):
            return ''
        return strip_ansi(super().format(record))


class _ConsoleHandler(logging.Handler):
    def __init__(self, console: Console) -> None:
        super().__init__()
        self.console = console

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = Text(self.format(record), no_wrap=True)
            if line:
                # The time prefix is always "[HH:MM:SS] ".
                line.stylize('dim', 0, 10)
                line.stylize(_LEVEL_STYLES.get(record.levelname, ''), 11, 11 + len(record.levelname))
            self.console.print(line, soft_wrap=True)
        except Exception:
            self.handleError(record)


def get_rich_log_handler(level: int = logging.INFO, no_color: bool = False) -> logging.Handler:
    handler = _ConsoleHandler(create_console(no_color=no_color))
    handler.setLevel(level)
    handler.setFormatter(_LogFormatter('[%(asctime)s] %(levelname)-8s %(message)s', datefmt='%H:%M:%S'))
    return handler


def strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE.sub('', text)


def is_colored(*, stderr: bool = True) -> bool:
    for handler in logging.getLogger(__package__).handlers:
        if isinstance(handler, _ConsoleHandler):
            console = handler.console if stderr else create_console(stderr=False, no_color=handler.console.no_color)
            return not console.no_color and console.color_system is not None
        if isinstance(handler, logging.FileHandler):
            return False
    return create_console(stderr=stderr).color_system is not None


def setup_logging(verbose: int = 0, log_file: t.Optional[str] = None, colored: bool = True, *, quiet: int = 0) -> None:
    """Log at INFO by default; net verbosity above zero enables DEBUG, -1 selects WARNING, and lower selects ERROR."""
    level = {1: logging.DEBUG, 0: logging.INFO, -1: logging.WARNING, -2: logging.ERROR}[
        max(-2, min(1, verbose - quiet))
    ]

    if log_file:
        handler: logging.Handler = logging.FileHandler(log_file)
        handler.setFormatter(_LogFormatter('[%(asctime)s] %(levelname)-8s %(message)s'))
    else:
        handler = get_rich_log_handler(level, not colored)

    package_logger = logging.getLogger(__package__)
    for old_handler in package_logger.handlers[:]:
        package_logger.removeHandler(old_handler)
        old_handler.close()
    package_logger.setLevel(level)
    package_logger.addHandler(handler)
    package_logger.propagate = False


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f'{seconds:.2f}s'
    minutes, seconds = divmod(int(seconds), 60)
    if minutes < 60:
        return f'{minutes}m {seconds:02d}s'
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02d}m {seconds:02d}s'


def print_build_summary(apps: t.Iterable['idf_build_apps.app.App'], *, no_color: bool = False) -> None:
    console = create_console(stderr=False, no_color=no_color)
    groups: t.Dict[BuildStatus, t.List[idf_build_apps.app.App]] = {}
    for app in apps:
        groups.setdefault(app.build_status, []).append(app)

    for status, title, style in (
        (BuildStatus.SUCCESS, 'Successfully built the following apps:', 'bold green'),
        (BuildStatus.SKIPPED, 'Skipped building the following apps:', 'bold yellow'),
        (BuildStatus.FAILED, 'Failed building the following apps:', 'bold red'),
        (BuildStatus.DISABLED, 'Disabled the following apps:', 'dim'),
    ):
        if status in groups:
            console.print(Text(title, style=style), soft_wrap=True)
            for app in groups[status]:
                console.print(Text('  ' + strip_ansi(str(app))), soft_wrap=True)
