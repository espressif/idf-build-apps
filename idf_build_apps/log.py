# SPDX-FileCopyrightText: 2023-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import logging
import os
import re
import typing as t
from datetime import datetime

from rich._log_render import LogRender
from rich.console import Console
from rich.console import ConsoleRenderable
from rich.containers import Renderables
from rich.highlighter import NullHighlighter
from rich.logging import RichHandler
from rich.text import Text
from rich.text import TextType

_COLORED: bool = True

_LEVEL_STYLES: t.Dict[str, str] = {
    'DEBUG': 'dim cyan',
    'INFO': 'cyan',
    'WARNING': 'bold yellow',
    'ERROR': 'bold red',
    'CRITICAL': 'bold white on red',
}

_PROGRESS_RE = re.compile(r'^(\(\d+/\d+\))\s+(Building app:)')
_PHASE_PREFIXES = (
    'Searching for apps',
    'Processing ',
    'Found ',
    'Using default ',
    '--default-build-targets',
    '--enable-preview-targets',
    '--additional-build-targets',
    'Generated build junit report',
    'Build all apps since ',
)
_STATUS_STYLES: t.Tuple[t.Tuple[str, str], ...] = (
    ('build success', 'bold green'),
    ('build failed', 'bold red'),
    ('skipped', 'yellow'),
    ('disabled', 'dim yellow'),
)


def _is_env_no_color() -> bool:
    return os.environ.get('NO_COLOR', '') != ''


def create_console(stderr: bool = True, no_color: bool = False) -> Console:
    disable_color = bool(no_color or _is_env_no_color())
    return Console(
        stderr=stderr,
        color_system=None if disable_color else 'auto',
        no_color=True if no_color else None,
        soft_wrap=True,
        highlight=False,
        markup=False,
    )


def is_colored() -> bool:
    return bool(_COLORED and not _is_env_no_color())


def get_stdout_console(colored: t.Optional[bool] = None) -> Console:
    use_color = _COLORED if colored is None else colored
    return create_console(stderr=False, no_color=not use_color)


def format_duration(seconds: float) -> str:
    clamped = max(0.0, float(seconds))
    if round(clamped, 2) < 60.0:
        return f'{clamped:.2f}s'

    total_seconds = round(clamped)
    hours, rem = divmod(total_seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f'{hours}h {minutes}m {secs}s'
    return f'{minutes}m {secs}s'


def _stylize_parenthesized_comment(
    text: Text,
    start: int,
    *,
    warning_aware: bool = False,
    base_style: str = 'dim',
) -> None:
    plain = text.plain
    if start >= len(plain):
        return
    if plain[start:].startswith(' ('):
        style = 'yellow' if warning_aware and 'with warnings' in plain[start:] else base_style
        text.stylize(style, start + 1, len(plain))


def _stylize_message(message_text: Text, level_name: str) -> None:
    plain = message_text.plain
    if not plain:
        return

    if level_name == 'DEBUG':
        message_text.stylize('dim')
        return

    if level_name in ('ERROR', 'CRITICAL'):
        if (plain.startswith('Last ') and ' lines from the build log ' in plain) or plain.startswith(
            'Build failed and keep_going=False'
        ):
            message_text.stylize('bold red')
        return

    if level_name == 'WARNING':
        if plain.startswith('Build failed'):
            message_text.stylize('bold yellow', 0, len('Build failed'))
        return

    if level_name != 'INFO':
        return

    if plain.startswith('[Ignored warning]'):
        prefix_len = len('[Ignored warning]')
        message_text.stylize('dim yellow', 0, prefix_len)
        if len(plain) > prefix_len:
            message_text.stylize('dim', prefix_len, len(plain))
        return

    progress_match = _PROGRESS_RE.match(plain)
    if progress_match:
        message_text.stylize('bold cyan', progress_match.start(1), progress_match.end(1))
        message_text.stylize('bold', progress_match.start(2), progress_match.end(2))
        return

    for status_label, status_style in _STATUS_STYLES:
        if plain == status_label or plain.startswith(f'{status_label} '):
            message_text.stylize(status_style, 0, len(status_label))
            _stylize_parenthesized_comment(
                message_text,
                len(status_label),
                warning_aware=(status_label == 'build success'),
                base_style='red' if status_label == 'build failed' else 'dim',
            )
            return

    if plain.startswith(_PHASE_PREFIXES):
        if plain.startswith('Found '):
            message_text.stylize('bold green')
        elif plain.startswith(('Searching for apps', 'Processing ')):
            message_text.stylize('bold cyan')
        else:
            message_text.stylize('cyan')


class _OneLineLogRender(LogRender):
    def __call__(  # type: ignore # the original method returns Table instead of Text
        self,
        console: Console,
        renderables: t.Iterable[ConsoleRenderable],
        log_time: t.Optional[datetime] = None,
        time_format: t.Optional[t.Union[str, t.Callable[[datetime], Text]]] = None,
        level: TextType = '',
        path: t.Optional[str] = None,
        line_no: t.Optional[int] = None,
        link_path: t.Optional[str] = None,
    ) -> t.Union[Text, Renderables]:
        output = Text(no_wrap=True)
        if self.show_time:
            log_time = log_time or console.get_datetime()
            time_format = time_format or self.time_format
            if callable(time_format):
                log_time_display = time_format(log_time)
            else:
                log_time_display = Text(log_time.strftime(time_format), style='dim')
            if self.omit_repeated_times and log_time_display == self._last_time:
                output.append(' ' * len(log_time_display), style='dim')
            else:
                output.append(log_time_display)
                if self.omit_repeated_times:
                    self._last_time = log_time_display
            output.pad_right(1)

        level_name = ''
        if self.show_level:
            if isinstance(level, Text):
                level_name = level.plain.strip()
                width = self.level_width or 8
                badge_style = _LEVEL_STYLES.get(level_name)
                if badge_style:
                    output.append(level_name.ljust(width), style=badge_style)
                else:
                    output.append(level)
                    if self.level_width:
                        output.pad_right(max(0, self.level_width - len(level)))
            elif level:
                level_name = str(level).strip()
                width = self.level_width or 8
                output.append(level_name.ljust(width), style=_LEVEL_STYLES.get(level_name, 'log.level'))
            output.pad_right(1)

        extra_renderables: t.List[ConsoleRenderable] = []
        for renderable in Renderables(renderables):  # type: ignore
            if isinstance(renderable, Text):
                renderable.no_wrap = True
                _stylize_message(renderable, level_name)
                output.append(renderable)
                output.pad_right(1)
            else:
                extra_renderables.append(renderable)

        if self.show_path and path:
            path_text = Text(style='log.path')
            path_text.append(path, style=f'link file://{link_path}' if link_path else '')
            if line_no:
                path_text.append(':')
                path_text.append(
                    f'{line_no}',
                    style=f'link file://{link_path}#{line_no}' if link_path else '',
                )
            output.append(path_text)
            output.pad_right(1)

        output.rstrip()
        if extra_renderables:
            return Renderables([output, *extra_renderables])
        return output


def get_rich_log_handler(level: int = logging.WARNING, no_color: bool = False) -> RichHandler:
    console = create_console(stderr=True, no_color=no_color)

    handler = RichHandler(
        level=level,
        console=console,
        show_time=True,
        show_level=True,
        show_path=False,
        omit_repeated_times=False,
        highlighter=NullHighlighter(),
        markup=False,
        rich_tracebacks=False,
        keywords=[],
    )
    handler._log_render = _OneLineLogRender(
        show_time=True,
        show_level=True,
        show_path=False,
        time_format='[%H:%M:%S]',
        omit_repeated_times=False,
        level_width=8,
    )

    return handler


def setup_logging(verbose: int = 0, log_file: t.Optional[str] = None, colored: bool = True) -> None:
    """
    Setup logging stream handler

    :param verbose: 0 - WARNING, 1 - INFO, 2 - DEBUG
    :param log_file: log file path
    :param colored: colored output or not
    :return: None
    """
    global _COLORED
    _COLORED = colored

    if not verbose:
        level = logging.WARNING
    elif verbose == 1:
        level = logging.INFO
    else:
        level = logging.DEBUG

    package_logger = logging.getLogger(__package__)
    package_logger.setLevel(level)

    if log_file:
        handler: logging.Handler = logging.FileHandler(log_file)
        handler.setLevel(level)
        handler.setFormatter(
            logging.Formatter(
                '[%(asctime)s] %(levelname)-8s %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S',
            )
        )
    else:
        handler = get_rich_log_handler(level, not colored)

    for existing_handler in list(package_logger.handlers):
        existing_handler.close()
    package_logger.handlers.clear()
    package_logger.addHandler(handler)

    package_logger.propagate = False  # don't propagate to root logger


def _stylize_summary_item(line: Text, app_str: str) -> None:
    for status_label, status_style in _STATUS_STYLES:
        token = f', {status_label}'
        idx = app_str.find(token)
        if idx != -1:
            start = 2 + idx + 2  # skip leading '  ' and ', '
            line.stylize(status_style, start, start + len(status_label))
            return


def print_build_summary(
    built_apps: t.Iterable[t.Any],
    skipped_apps: t.Iterable[t.Any],
    failed_apps: t.Iterable[t.Any],
    disabled_apps: t.Iterable[t.Any],
    colored: t.Optional[bool] = None,
) -> None:
    console = get_stdout_console(colored)

    sections = (
        ('Successfully built the following apps', list(built_apps), 'bold green'),
        ('Skipped building the following apps', list(skipped_apps), 'bold yellow'),
        ('Failed building the following apps', list(failed_apps), 'bold red'),
        ('Disabled the following apps', list(disabled_apps), 'dim bold'),
    )

    printed_any = False
    for title, apps, header_style in sections:
        if not apps:
            continue
        if printed_any:
            console.print()
        printed_any = True

        header = Text(f'{title} ({len(apps)}):', style=header_style, no_wrap=True)
        console.print(header)
        for app in apps:
            app_str = str(app)
            line = Text(f'  {app_str}', no_wrap=True)
            _stylize_summary_item(line, app_str)
            console.print(line)
