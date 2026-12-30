# PYTHON_ARGCOMPLETE_OK

# SPDX-FileCopyrightText: 2022-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import argparse
import json
import logging
import os
import sys
import textwrap
import typing as t
from concurrent.futures import FIRST_COMPLETED
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait
from contextlib import closing
from contextvars import copy_context
from pathlib import Path
from time import perf_counter

import argcomplete
from pydantic import Field
from pydantic import create_model

from idf_build_apps.args import BuildArguments
from idf_build_apps.args import DumpManifestShaArguments
from idf_build_apps.args import FindArguments
from idf_build_apps.args import FindBuildArguments
from idf_build_apps.args import add_args_to_parser
from idf_build_apps.args import apply_config_file

from .app import App
from .app import AppDeserializer
from .autocompletions import activate_completions
from .constants import BuildStatus
from .constants import completion_instructions
from .finder import _find_apps
from .junit import TestCase
from .junit import TestReport
from .junit import TestSuite
from .log import format_duration
from .log import print_build_summary
from .manifest.manifest import DEFAULT_BUILD_TARGETS
from .manifest.manifest import Manifest
from .utils import AutocompleteActivationError
from .utils import InvalidCommand
from .utils import drop_none_kwargs
from .utils import get_parallel_start_stop
from .utils import to_list

LOGGER = logging.getLogger(__name__)


def find_apps(
    paths: t.Union[t.List[str], str, None] = None,
    target: t.Optional[str] = None,
    *,
    find_arguments: t.Optional[FindBuildArguments] = None,
    config_file: t.Optional[str] = None,
    **kwargs,
) -> t.List[App]:
    """
    Find apps in the given paths for the specified target. For all kwargs, please refer to `FindArguments`

    :return: list of found apps
    """
    if config_file:
        apply_config_file(config_file)

    # compatible with old usage
    ## `preserve`
    if 'preserve' in kwargs:
        LOGGER.warning(
            'DEPRECATED: Passing "preserve" directly is deprecated. '
            'Pass "no_preserve" instead to disable preserving the build directory'
        )
        kwargs['no_preserve'] = not kwargs.pop('preserve')

    if find_arguments is None:
        find_arguments = FindArguments(
            paths=to_list(paths),  # type: ignore
            target=target,  # type: ignore
            **kwargs,
        )

    start = perf_counter()
    apps: t.Set[App] = set()
    if find_arguments.target == 'all':
        targets = DEFAULT_BUILD_TARGETS.get()
        LOGGER.info('Searching for apps by default build targets: %s', targets)
    else:
        targets = [find_arguments.target]
        LOGGER.info('Searching for apps by target: %s', find_arguments.target)

    for _t in targets:
        for _p in find_arguments.paths:
            LOGGER.debug('Searching for apps in path %s for target %s', _p, _t)
            apps.update(
                _find_apps(
                    _p,
                    _t,
                    app_cls=find_arguments.build_system,  # type: ignore
                    args=find_arguments,
                )
            )

    LOGGER.info('Found %d apps in total in %s', len(apps), format_duration(perf_counter() - start))

    return sorted(apps, key=lambda app: app._sort_key())


def _build_paths(app: App, index: int) -> t.Tuple[t.Set[Path], t.Set[Path]]:
    app = app.model_copy(update={'index': index})
    paths = {
        Path(path).resolve()
        for path in (app.app_dir, app.work_dir, app.build_path, app.build_log_path, app.size_json_path)
        if path is not None
    }
    return paths, {parent for path in paths for parent in path.parents}


def _build_concurrently(
    apps: t.Iterable[t.Tuple[int, App]],
    build_app: t.Callable[[int, App], None],
    max_workers: int,
    keep_going: bool,
) -> t.Generator[App, None, None]:
    pending = {index: (app, *_build_paths(app, index)) for index, app in apps}
    running: t.Dict[Future[None], t.Tuple[int, App, t.Set[Path], t.Set[Path]]] = {}
    stop_starting = False
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while running or (pending and not stop_starting):
            if not stop_starting and len(running) < max_workers:
                paths_in_use = {path for _, _, paths, _ in running.values() for path in paths}
                parents_in_use = {parent for _, _, _, parents in running.values() for parent in parents}
                started = []
                for index, (app, paths, parents) in pending.items():
                    if len(running) == max_workers:
                        break
                    if (
                        paths.isdisjoint(paths_in_use)
                        and paths.isdisjoint(parents_in_use)
                        and parents.isdisjoint(paths_in_use)
                    ):
                        running[pool.submit(copy_context().run, build_app, index, app)] = (index, app, paths, parents)
                        started.append(index)
                    # Reserve blocked paths too, so overlapping apps build in input order.
                    paths_in_use.update(paths)
                    parents_in_use.update(parents)
                for index in started:
                    del pending[index]

            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in sorted(done, key=lambda future: running[future][0]):
                future.result()
                _, app, _, _ = running.pop(future)
                if app.build_status == BuildStatus.FAILED and not keep_going:
                    stop_starting = True
                yield app


def build_apps(
    apps: t.Union[t.List[App], App, None] = None,
    *,
    build_arguments: t.Optional[BuildArguments] = None,
    config_file: t.Optional[str] = None,
    **kwargs,
) -> int:
    """
    Build all the specified apps. For all kwargs, please refer to `BuildArguments`

    :return: exit code
    """
    if config_file:
        apply_config_file(config_file)

    # compatible with old usage
    ## `check_app_dependencies`
    if 'check_app_dependencies' in kwargs:
        LOGGER.warning(
            'DEPRECATED: Passing "check_app_dependencies" directly is deprecated. '
            'Pass "modified_components" instead to enable dependency-driven build feature'
        )
        kwargs.pop('check_app_dependencies')

    if build_arguments is None:
        build_arguments = BuildArguments(
            **kwargs,
        )

    apps = to_list(apps)
    if apps is None:
        apps = find_apps(find_arguments=build_arguments)

    test_suite = TestSuite('build_apps')

    start, stop = get_parallel_start_stop(len(apps), build_arguments.parallel_count, build_arguments.parallel_index)
    LOGGER.info('Processing %d total apps: building apps %d-%d', len(apps), start, stop)

    # cleanup collect files if exists at this early-stage
    for f in (build_arguments.collect_app_info, build_arguments.collect_size_info, build_arguments.junitxml):
        if f and os.path.isfile(f):
            LOGGER.debug('Removing existing collect file: %s', f)
            os.remove(f)

    exit_code = 0

    # create empty files, avoid no file when no app is built
    if build_arguments.collect_app_info:
        LOGGER.debug('Creating empty app info file: %s', build_arguments.collect_app_info)
        Path(build_arguments.collect_app_info).touch()
    if build_arguments.collect_size_info:
        LOGGER.debug('Creating empty size info file: %s', build_arguments.collect_size_info)
        Path(build_arguments.collect_size_info).touch()

    selected = [(index, app) for index, app in enumerate(apps, 1) if start <= index <= stop]
    concurrent = build_arguments.build_concurrency > 1 and not build_arguments.dry_run
    workers = min(build_arguments.build_concurrency, len(selected))

    def build_app(index: int, app: App) -> None:
        app.dry_run = build_arguments.dry_run
        app.index = index
        app.verbose = build_arguments.build_verbose
        app.copy_sdkconfig = build_arguments.copy_sdkconfig

        if index > start:
            LOGGER.info('', extra={'app_separator': True})
        LOGGER.info('(%d/%d) Building app: %s', index, len(apps), app)

        app.build(
            manifest_rootpath=build_arguments.manifest_rootpath,
            modified_components=build_arguments.modified_components,
            modified_files=build_arguments.modified_files,
            check_app_dependencies=build_arguments.dependency_driven_build_enabled,
        )

    def build_sequentially() -> t.Generator[App, None, None]:
        for index, app in selected:
            build_app(index, app)
            yield app

    completed = (
        _build_concurrently(selected, build_app, workers, build_arguments.keep_going)
        if concurrent and workers
        else build_sequentially()
    )
    with closing(completed):
        for app in completed:
            test_suite.add_test_case(TestCase.from_app(app))

            duration = format_duration(app._build_duration)
            if app.build_comment:
                LOGGER.info('  %s (%s, %s)', app.build_status.value, duration, app.build_comment)
            else:
                LOGGER.info('  %s (%s)', app.build_status.value, duration)

            if build_arguments.collect_app_info:
                with open(build_arguments.collect_app_info, 'a') as fw:
                    fw.write(app.to_json() + '\n')
                LOGGER.debug('Recorded app info in file: %s', build_arguments.collect_app_info)

            if app.build_status == BuildStatus.FAILED:
                if build_arguments.keep_going:
                    LOGGER.warning('  Build failed but keep_going=True, continuing with next app')
                elif not concurrent:
                    LOGGER.error('  Build failed and keep_going=False, stopping build process')
                    return 1
                elif not exit_code:
                    LOGGER.error('  Build failed and keep_going=False, finishing only builds already started')
                exit_code = 1
            elif app.build_status == BuildStatus.SUCCESS:
                if build_arguments.collect_size_info and app.size_json_path:
                    if os.path.isfile(app.size_json_path):
                        with open(build_arguments.collect_size_info, 'a') as fw:
                            fw.write(
                                json.dumps(
                                    {
                                        'app_name': app.name,
                                        'config_name': app.config_name,
                                        'target': app.target,
                                        'path': app.size_json_path,
                                    }
                                )
                                + '\n'
                            )
                        LOGGER.debug('Recorded size info file path: %s', build_arguments.collect_size_info)

    if build_arguments.junitxml:
        TestReport([test_suite], build_arguments.junitxml).create_test_report()

    return exit_code


class IdfBuildAppsCliFormatter(argparse.HelpFormatter):
    LINE_SEP = '$LINE_SEP$'

    def _split_lines(self, text, width):
        parts = text.split(self.LINE_SEP)

        text = self._whitespace_matcher.sub(' ', parts[0]).strip()
        return textwrap.wrap(text, width) + parts[1:]

    def _get_help_string(self, action):
        """
        Add the default value to the option help message.

        ArgumentDefaultsHelpFormatter and BooleanOptionalAction when it isn't
        already present. This code will do that, detecting corner cases to
        prevent duplicates or cases where it wouldn't make sense to the end
        user.
        """
        _help = action.help
        if _help is None:
            _help = ''

        if action.dest == 'config_file':
            return _help

        if action.default is not argparse.SUPPRESS:
            if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
                default_type = bool
            elif action.type is not None:
                default_type = action.type
            elif action.default is None:
                default_type = str
            else:
                default_type = type(action.default)

            if action.nargs in [argparse.ZERO_OR_MORE, argparse.ONE_OR_MORE]:
                _type = f'list[{default_type.__name__}]'
            else:
                _type = default_type.__name__

            defaulting_nargs = [argparse.OPTIONAL, argparse.ZERO_OR_MORE]
            if action.option_strings or action.nargs in defaulting_nargs:
                _help += f'{self.LINE_SEP} - default: %(default)s'

            _help += f'{self.LINE_SEP} - config name: {action.dest}'
            _help += f'{self.LINE_SEP} - config type: {_type}'

        return _help


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Tools for building ESP-IDF related apps. '
        'Some CLI options can be expanded by the following placeholders, like "--work-dir", "--build-dir", etc.:\n'
        '- @t: would be replaced by the target chip type\n'
        '- @w: would be replaced by the wildcard, usually the sdkconfig\n'
        '- @n: would be replaced by the app name\n'
        '- @f: would be replaced by the escaped app path (replaced "/" to "_")\n'
        '- @v: Would be replaced by the ESP-IDF version like `5_3_0`\n'
        '- @i: would be replaced by the build index (only available in `build` command)\n'
        '- @p: would be replaced by the parallel index (only available in `build` command)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = parser.add_subparsers(dest='action', required=True)

    common_args = argparse.ArgumentParser(add_help=False)
    common_args.add_argument('--config-file', help='Path to the config file')

    ########
    # Find #
    ########
    find_parser = actions.add_parser(
        'find',
        help='Find the buildable applications. Run `idf-build-apps find --help` for more information on a command.',
        description='Find the buildable applications in the given path or paths for specified chips. '
        '`--path` and `--target` options must be provided. '
        'By default, print the found apps in stdout. '
        'To find apps for all chips use the `--target` option with the `all` argument.',
        formatter_class=IdfBuildAppsCliFormatter,
        parents=[common_args],
    )
    add_args_to_parser(FindArguments, find_parser)

    #########
    # Build #
    #########
    build_parser = actions.add_parser(
        'build',
        help='Build the found applications. Run `idf-build-apps build --help` for more information on a command.',
        description='Build the application in the given path or paths for specified chips. '
        '`--path` and `--target` options must be provided.',
        formatter_class=IdfBuildAppsCliFormatter,
        parents=[common_args],
    )
    add_args_to_parser(BuildArguments, build_parser)

    ###############
    # Completions #
    ###############
    completions_parser = actions.add_parser(
        'completions',
        help='Add the autocompletion activation script to the shell rc file. '
        'Run `idf-build-apps completions --help` for more information on a command.',
        description='Without `--activate` option print instructions for manual activation. '
        'With the `--activate` option, add the autocompletion activation script to the shell rc file '
        'for bash, zsh, or fish. Other shells are not supported.'
        'The `--shell` option is used only with the `--activate` option, '
        'if provided, add the autocompletion activation script to the given shell; '
        'without this argument, will detect shell type automatically. '
        'May need to restart or re-login for the autocompletion to start working',
        formatter_class=IdfBuildAppsCliFormatter,
    )
    completions_parser.add_argument(
        '-a', '--activate', action='store_true', help='Activate autocompletion automatically and permanently. '
    )
    completions_parser.add_argument(
        '-s',
        '--shell',
        choices=['bash', 'zsh', 'fish'],
        help='Specify the shell type for the autocomplete activation script.',
    )

    ############################
    # Dump Manifest SHA Values #
    ############################
    dump_manifest_parser = actions.add_parser(
        'dump-manifest-sha',
        help='Dump the manifest files SHA values. '
        'This could be useful in CI to check if the manifest files are changed.',
        parents=[common_args],
    )
    add_args_to_parser(DumpManifestShaArguments, dump_manifest_parser)

    return parser


def handle_completions(args: argparse.Namespace) -> None:
    if args.activate:
        if not args.shell:
            args.shell = 'auto'
        activate_completions(args.shell)
    elif not args.activate and args.shell:
        raise AutocompleteActivationError('The --shell option can only be used with the --activate option.')
    else:
        print(completion_instructions)


def main():
    parser = get_parser()
    argcomplete.autocomplete(parser)
    args = parser.parse_args()

    if args.action == 'completions':
        handle_completions(args)
        sys.exit(0)

    kwargs = vars(args)
    action = kwargs.pop('action')
    config_file = kwargs.pop('config_file')
    kwargs_without_none = drop_none_kwargs(kwargs)
    if config_file:
        apply_config_file(config_file)

    if action == 'dump-manifest-sha':
        arguments = DumpManifestShaArguments(**kwargs_without_none)
        Manifest.from_files(arguments.manifest_files, common_components=arguments.common_components).dump_sha_values(
            arguments.output
        )
        sys.exit(0)

    if action == 'find':
        arguments: t.Union[FindArguments, BuildArguments] = FindArguments(**kwargs_without_none)
    else:
        arguments = BuildArguments(**kwargs_without_none)

    # real call starts here
    # build also needs to find first
    apps = find_apps(find_arguments=arguments)

    if isinstance(arguments, FindArguments):  # find only
        if arguments.output:
            os.makedirs(os.path.dirname(os.path.realpath(arguments.output)), exist_ok=True)
            with open(arguments.output, 'w') as fw:
                if arguments.output_format == 'raw':
                    fw.writelines(app.to_json() + '\n' for app in apps)
                elif arguments.output_format == 'json':
                    fw.write(json.dumps([app.model_dump() for app in apps], indent=2))
                else:
                    raise InvalidCommand(f'Output format {arguments.output_format} is not supported.')
        else:
            for app in apps:
                print(app)

        sys.exit(0)

    # build
    if arguments.no_preserve:
        for app in apps:
            app.preserve = False

    ret_code = build_apps(apps, build_arguments=arguments)

    print_build_summary(apps, no_color=arguments.no_color or bool(arguments.log_file))

    if ret_code != 0:
        sys.exit(ret_code)


def json_to_app(json_str: str, extra_classes: t.Optional[t.List[t.Type[App]]] = None) -> App:
    """
    Deserialize json string to App object

    .. note::

        You can pass extra_cls to support custom App class. A custom App class must be a subclass of App, and have a
        different value of `build_system`. For example, a custom CMake app

        .. code:: python

           class CustomApp(CMakeApp):
               build_system: Literal['custom_cmake'] = 'custom_cmake'

        Then you can pass the :class:`CustomApp` class to the :attr:`extra_cls` argument

        .. code:: python

           json_str = CustomApp('.', 'esp32').to_json()
           json_to_app(json_str, extra_classes=[CustomApp])

    :param json_str: json string
    :param extra_classes: extra App class
    :return: App object
    """
    _known_classes = list(FindArguments()._KNOWN_APP_CLASSES.values())
    if extra_classes:
        _known_classes.extend(extra_classes)

    custom_deserializer = create_model(
        '_CustomDeserializer',
        app=(t.Union[tuple(_known_classes)], Field(discriminator='build_system')),  # type: ignore[arg-type]
        __base__=AppDeserializer,
    )

    return custom_deserializer.from_json(json_str)


def json_list_files_to_apps(
    json_list_filepaths: t.List[str],
    extra_classes: t.Optional[t.List[t.Type[App]]] = None,
) -> t.List[App]:
    """
    Deserialize a list of json strings to App objects

    :param json_list_filepaths: filepath to the files, each line is a json string
    :param extra_classes: extra App class
    :return: list of App object
    """
    _known_classes = list(FindArguments()._KNOWN_APP_CLASSES.values())
    if extra_classes:
        _known_classes.extend(extra_classes)

    custom_deserializer = create_model(
        '_CustomDeserializer',
        app=(t.Union[tuple(_known_classes)], Field(discriminator='build_system')),  # type: ignore[arg-type]
        __base__=AppDeserializer,
    )

    jsons = []
    for fp in json_list_filepaths:
        with open(fp) as fr:
            jsons.extend(fr.readlines())

    return custom_deserializer.from_json_list(jsons)
