# SPDX-FileCopyrightText: 2022-2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import fnmatch
import functools
import logging
import os
import os.path
import re
import typing as t
from pathlib import Path

from .app import _APP_DIR_ENTRIES_CACHE
from .app import _SDKCONFIG_LINES_CACHE
from .app import App
from .app import CMakeApp
from .app import MakeApp
from .app import _existing_sdkconfig_files
from .app import _read_sdkconfig_lines
from .app import _sdkconfig_defaults_candidates
from .app import _sdkconfig_target_from_match
from .app import _sdkconfig_target_with_overrides
from .args import FindArguments
from .constants import ALL_TARGETS
from .constants import BuildStatus
from .manifest.manifest import DEFAULT_BUILD_TARGETS
from .utils import ConfigRule
from .utils import config_rules_from_str
from .utils import to_absolute_path

LOGGER = logging.getLogger(__name__)

_CMAKE_IS_APP_FUNC = getattr(CMakeApp.is_app, '__func__', None)
_MAKE_IS_APP_FUNC = getattr(MakeApp.is_app, '__func__', None)
_ORIG_APP_INIT = App.__init__
_ORIG_APP_MODEL_POST_INIT = App.model_post_init
_ORIG_APP_INITIALIZE_HOOK = App._initialize_hook
_ORIG_APP_PROCESS_SDKCONFIG = App._process_sdkconfig_files
_ORIG_APP_SUPPORTED_TARGETS = App.supported_targets
_ORIG_MAKE_SUPPORTED_TARGETS = MakeApp.supported_targets
_ORIG_APP_SUPPORTED_TOOLCHAINS = App.supported_toolchains
_ORIG_APP_CHECK_SHOULD_BUILD = App.check_should_build
_ORIG_APP_SDKCONFIG_DEFAULTS_CANDIDATES = App.sdkconfig_defaults_candidates


@functools.lru_cache(maxsize=32768)
def _realpath_cached(path: str, cwd: str) -> str:  # noqa: ARG001
    return os.path.realpath(path)


def _realpath_no_expand(path: str) -> str:
    return _realpath_cached(path, '' if os.path.isabs(path) else os.getcwd())


@functools.lru_cache(maxsize=256)
def _compile_rule_regex(file_name: str) -> t.Optional[t.Pattern[str]]:
    if '*' in file_name:
        return re.compile(r'.*' + file_name.replace('.', r'\.').replace('*', r'(.*)'))
    return None


def _can_bypass_app_init(app_cls: t.Type[App]) -> bool:
    return (
        app_cls.__init__ is _ORIG_APP_INIT
        and app_cls.model_post_init is _ORIG_APP_MODEL_POST_INIT
        and app_cls._initialize_hook is _ORIG_APP_INITIALIZE_HOOK
        and app_cls._process_sdkconfig_files is _ORIG_APP_PROCESS_SDKCONFIG
        and app_cls.supported_targets in (_ORIG_APP_SUPPORTED_TARGETS, _ORIG_MAKE_SUPPORTED_TARGETS)
        and app_cls.supported_toolchains is _ORIG_APP_SUPPORTED_TOOLCHAINS
        and app_cls.check_should_build is _ORIG_APP_CHECK_SHOULD_BUILD
        and app_cls.sdkconfig_defaults_candidates is _ORIG_APP_SDKCONFIG_DEFAULTS_CANDIDATES
    )


def _is_target_specific(filepath: str) -> bool:
    for target in ALL_TARGETS:
        if filepath.endswith(f'.{target}'):
            return True

    return False


def _find_app_configs_from_dir(
    path: str,
    entry_map: t.Optional[t.Dict[str, os.DirEntry]],
    parsed_rules: t.List[ConfigRule],
) -> t.List[t.Tuple[t.Optional[str], str]]:
    app_configs: t.List[t.Tuple[t.Optional[str], str]] = []  # List of (sdkconfig_path, config_name) tuples
    default_config_name = ''
    sdkconfig_paths_matched = False
    real_root: t.Optional[str] = None
    fnmatch_fn = fnmatch.fnmatch if os.name == 'nt' else fnmatch.fnmatchcase

    def _match_rule(pattern: str) -> t.List[str]:
        nonlocal real_root
        if entry_map is None or '/' in pattern or '\\' in pattern or '**' in pattern or pattern in ('.', '..'):
            return sorted(str(p.resolve()) for p in Path(path).glob(pattern))

        if '*' in pattern or '?' in pattern or '[' in pattern:
            matched: t.List[str] = []
            for name, entry in entry_map.items():
                if fnmatch_fn(name, pattern):
                    if entry.is_symlink():
                        matched.append(os.path.realpath(entry.path))
                    else:
                        if real_root is None:
                            real_root = _realpath_no_expand(path)
                        matched.append(os.path.join(real_root, name))
            return sorted(matched)

        exact_entry = entry_map.get(pattern)
        if exact_entry is None:
            return []
        if exact_entry.is_symlink():
            if not os.path.exists(exact_entry.path):
                return []
            return [os.path.realpath(exact_entry.path)]
        if real_root is None:
            real_root = _realpath_no_expand(path)
        return [os.path.join(real_root, exact_entry.name)]

    for rule in parsed_rules:
        if rule.negated:
            continue

        if not rule.file_name:
            default_config_name = rule.config_name
            continue

        sdkconfig_paths = _match_rule(rule.file_name)

        if sdkconfig_paths:
            sdkconfig_paths_matched = True  # skip the next block for no wildcard config rules

        pattern_re = _compile_rule_regex(rule.file_name)
        for sdkconfig_path in sdkconfig_paths:
            if _is_target_specific(sdkconfig_path):
                LOGGER.debug('=> Skipping sdkconfig file `%s` which is target-specific', sdkconfig_path)
                continue

            # Figure out the config name
            config_name = rule.config_name or ''
            if pattern_re is not None:
                groups = pattern_re.match(sdkconfig_path)
                assert groups
                config_name = groups.group(1)

            app_configs.append((sdkconfig_path, config_name))

    # Apply negation rules
    negated_paths: t.Set[str] = set()
    for rule in parsed_rules:
        if not rule.negated:
            continue
        negated_paths.update(_match_rule(rule.file_name))

    if negated_paths:
        app_configs = [(p, n) for p, n in app_configs if p not in negated_paths]

    # no config rules matched, use default app
    if not sdkconfig_paths_matched:
        app_configs.append((None, default_config_name))

    return app_configs


def find_app_configs(
    path: str,
    config_rules: t.Optional[t.List[str]] = None,
    *,
    target: t.Optional[str] = None,
    sdkconfig_defaults: t.Optional[str] = None,
) -> t.List[t.Tuple[t.Optional[str], str]]:
    """Resolve sdkconfig files and names without constructing App objects.

    When target is given, reject configurations that explicitly specify another
    CONFIG_IDF_TARGET in their sdkconfig defaults or selected config file.
    """
    app_configs = _find_app_configs_from_dir(path, None, config_rules_from_str(config_rules))

    if target is None:
        return app_configs

    defaults = _sdkconfig_defaults_candidates(sdkconfig_defaults)
    matching_configs: t.List[t.Tuple[t.Optional[str], str]] = []
    expand_windows_env = os.name == 'nt'
    for selected_path, config_name in app_configs:
        defined_target = None
        for candidate in _existing_sdkconfig_files(path, defaults, selected_path):
            for line in _read_sdkconfig_lines(candidate):
                if '$' in line or (expand_windows_env and '%' in line):
                    line = os.path.expandvars(line)
                if '=' in line:
                    file_target = _sdkconfig_target_from_match(App.SDKCONFIG_LINE_REGEX.match(line))
                    if file_target is not None:
                        defined_target = file_target
        defined_target = _sdkconfig_target_with_overrides(defined_target)
        if defined_target is None or defined_target == target:
            matching_configs.append((selected_path, config_name))

    return matching_configs


def _build_and_filter_app(
    path: str,
    target: str,
    sdkconfig_path: t.Optional[str],
    config_name: str,
    *,
    app_cls: t.Type[App],
    args: FindArguments,
    dep_build_enabled: bool,
    modified_manifest_folders: t.Optional[t.Set[str]],
) -> t.Optional[App]:
    app = app_cls(
        path,
        target,
        sdkconfig_path=sdkconfig_path,
        config_name=config_name,
        work_dir=args.work_dir,
        build_dir=args.build_dir,
        build_log_filename=args.build_log_filename,
        size_json_filename=args.size_json_filename,
        size_json_extra_args=args.size_json_extra_args,
        check_warnings=args.check_warnings,
        sdkconfig_defaults_str=args.sdkconfig_defaults,
    )

    if app.sdkconfig_files_defined_idf_target and app.target != app.sdkconfig_files_defined_idf_target:
        LOGGER.debug(
            'Project %s with config %s defined CONFIG_IDF_TARGET=%s, Ignoring target %s',
            app.app_dir,
            app.config_name or 'default',
            app.sdkconfig_files_defined_idf_target,
            target,
        )
        return None

    app.check_should_build(
        manifest_rootpath=args.manifest_rootpath,
        modified_manifest_rules_folders=modified_manifest_folders,
        modified_components=args.modified_components,
        modified_files=args.modified_files,
        check_app_dependencies=dep_build_enabled,
    )
    app.check_should_test()

    if app.build_status == BuildStatus.DISABLED:
        LOGGER.debug('=> Disabled. Reason: %s', app.build_comment or 'Unknown')
        should_include = args.include_disabled_apps
    elif app.build_status == BuildStatus.SKIPPED:
        LOGGER.debug('=> Skipped. Reason: %s', app.build_comment or 'Unknown')
        should_include = args.include_skipped_apps
    else:
        should_include = True

    if should_include:
        LOGGER.debug('Found app: %s', app)
        return app

    return None


def _evaluate_app_dir_multi(
    path: str,
    targets: t.Sequence[str],
    *,
    app_cls: t.Type[App],
    args: FindArguments,
    entry_map: t.Optional[t.Dict[str, os.DirEntry]],
    parsed_rules: t.Optional[t.List[ConfigRule]],
    can_bypass: bool,
    dep_build_enabled: bool,
    modified_manifest_folders: t.Optional[t.Set[str]],
) -> t.Tuple[t.List[App], t.Set[str]]:
    if entry_map is not None:
        is_app_func = getattr(app_cls.is_app, '__func__', None)
        if is_app_func is _CMAKE_IS_APP_FUNC and 'CMakeLists.txt' not in entry_map:
            LOGGER.debug('Skipping. %s is not an app', path)
            return [], set()
        if is_app_func is _MAKE_IS_APP_FUNC and 'Makefile' not in entry_map:
            LOGGER.debug('Skipping. %s is not an app', path)
            return [], set()

    if not app_cls.is_app(path):
        LOGGER.debug('Skipping. %s is not an app', path)
        return [], set()

    entries_token = None
    if entry_map is not None and can_bypass:
        entries_token = _APP_DIR_ENTRIES_CACHE.set((path, entry_map))

    try:
        configs = (
            _find_app_configs_from_dir(path, entry_map, parsed_rules)
            if parsed_rules is not None
            else find_app_configs(path, args.config_rules)
        )

        apps: t.List[App] = []
        found_targets: t.Set[str] = set()

        if can_bypass:
            defaults = _sdkconfig_defaults_candidates(args.sdkconfig_defaults)
            manifest = app_cls.MANIFEST
            manifest_rule = manifest.most_suitable_rule(path) if manifest is not None else None
            toolchain = os.getenv('IDF_TOOLCHAIN', 'gcc')
            toolchain_admitted = (
                (toolchain in manifest_rule.supported_toolchains) if manifest_rule is not None else (toolchain == 'gcc')
            )
            expand_windows_env = os.name == 'nt'
            is_make_app = app_cls.supported_targets is _ORIG_MAKE_SUPPORTED_TARGETS

            for p, n in configs:
                defined_target: t.Optional[str] = None
                for candidate in _existing_sdkconfig_files(path, defaults, p):
                    for line in _read_sdkconfig_lines(candidate):
                        if '$' in line or (expand_windows_env and '%' in line):
                            line = os.path.expandvars(line)
                        if '=' in line:
                            file_target = _sdkconfig_target_from_match(App.SDKCONFIG_LINE_REGEX.match(line))
                            if file_target is not None:
                                defined_target = file_target
                defined_target = _sdkconfig_target_with_overrides(defined_target)

                supported_targets_set: t.Optional[t.Set[str]] = None
                if not args.include_disabled_apps:
                    if not toolchain_admitted:
                        supported_targets_set = set()
                    elif manifest_rule is not None:
                        supported_targets_set = set(manifest_rule.enable_build_targets(defined_target, n))
                    elif defined_target:
                        supported_targets_set = {defined_target}
                    elif is_make_app:
                        supported_targets_set = {'esp8266', *DEFAULT_BUILD_TARGETS.get()}
                    else:
                        supported_targets_set = set(DEFAULT_BUILD_TARGETS.get())

                for target in targets:
                    if defined_target and target != defined_target:
                        continue
                    if supported_targets_set is not None and target not in supported_targets_set:
                        continue

                    app = _build_and_filter_app(
                        path,
                        target,
                        p,
                        n,
                        app_cls=app_cls,
                        args=args,
                        dep_build_enabled=dep_build_enabled,
                        modified_manifest_folders=modified_manifest_folders,
                    )
                    if app is not None:
                        apps.append(app)
                        found_targets.add(target)
        else:
            for target in targets:
                for p, n in configs:
                    app = _build_and_filter_app(
                        path,
                        target,
                        p,
                        n,
                        app_cls=app_cls,
                        args=args,
                        dep_build_enabled=dep_build_enabled,
                        modified_manifest_folders=modified_manifest_folders,
                    )
                    if app is not None:
                        apps.append(app)
                        found_targets.add(target)

        return apps, found_targets
    finally:
        if entries_token is not None:
            _APP_DIR_ENTRIES_CACHE.reset(entries_token)


def _get_apps_from_path(
    path: str,
    target: str,
    *,
    app_cls: t.Type[App] = CMakeApp,
    args: FindArguments,
) -> t.List[App]:
    dep_build_enabled = args.dependency_driven_build_enabled
    modified_manifest_folders = args.modified_manifest_rules_folders
    can_bypass = _can_bypass_app_init(app_cls)

    lines_token = None
    if can_bypass and _SDKCONFIG_LINES_CACHE.get() is None:
        lines_token = _SDKCONFIG_LINES_CACHE.set({})
    try:
        apps, _ = _evaluate_app_dir_multi(
            path,
            [target],
            app_cls=app_cls,
            args=args,
            entry_map=None,
            parsed_rules=None,
            can_bypass=can_bypass,
            dep_build_enabled=dep_build_enabled,
            modified_manifest_folders=modified_manifest_folders,
        )
        return sorted(apps)
    finally:
        if lines_token is not None:
            _SDKCONFIG_LINES_CACHE.reset(lines_token)


def _find_apps_multi(
    paths: t.Sequence[str],
    targets: t.Sequence[str],
    *,
    app_cls: t.Type[App] = CMakeApp,
    args: FindArguments,
) -> t.List[App]:
    if not paths or not targets:
        return []

    targets_tuple = tuple(dict.fromkeys(targets))
    LOGGER.debug(
        'Looking for %s apps in %s%s with targets %s',
        app_cls.__name__,
        paths,
        ' recursively' if args.recursive else '',
        targets_tuple,
    )

    dep_build_enabled = args.dependency_driven_build_enabled
    modified_manifest_folders = args.modified_manifest_rules_folders
    parsed_rules = config_rules_from_str(args.config_rules)
    can_bypass = _can_bypass_app_init(app_cls)

    lines_token = _SDKCONFIG_LINES_CACHE.set({}) if can_bypass else None
    try:
        apps_set: t.Set[App] = set()

        if not args.recursive:
            if args.exclude:
                LOGGER.debug('--exclude option is ignored when used without --recursive')

            for _p in paths:
                found_apps, _ = _evaluate_app_dir_multi(
                    _p,
                    targets_tuple,
                    app_cls=app_cls,
                    args=args,
                    entry_map=None,
                    parsed_rules=parsed_rules,
                    can_bypass=can_bypass,
                    dep_build_enabled=dep_build_enabled,
                    modified_manifest_folders=modified_manifest_folders,
                )
                apps_set.update(found_apps)

            return sorted(apps_set)

        exclude_set: t.Set[str] = {to_absolute_path(p) for p in args.exclude or []}
        for _p in paths:
            stack: t.List[t.Tuple[str, str, t.Tuple[str, ...]]] = [(_p, to_absolute_path(_p), targets_tuple)]
            while stack:
                cur_root, abs_root, active_targets = stack.pop()
                LOGGER.debug('Entering %s', cur_root)
                if abs_root in exclude_set:
                    LOGGER.debug('=> Skipping %s (excluded)', cur_root)
                    continue

                if os.path.basename(abs_root) == 'managed_components':  # idf-component-manager
                    LOGGER.debug('=> Skipping %s (managed components)', abs_root)
                    continue

                entry_map: t.Dict[str, os.DirEntry] = {}
                subdirs: t.List[t.Tuple[str, str]] = []
                try:
                    with os.scandir(cur_root) as it:
                        for entry in it:
                            entry_map[entry.name] = entry
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    subdirs.append((entry.path, os.path.join(abs_root, entry.name)))
                            except OSError:
                                pass
                except OSError:
                    continue

                found_apps, found_targets = _evaluate_app_dir_multi(
                    cur_root,
                    active_targets,
                    app_cls=app_cls,
                    args=args,
                    entry_map=entry_map,
                    parsed_rules=parsed_rules,
                    can_bypass=can_bypass,
                    dep_build_enabled=dep_build_enabled,
                    modified_manifest_folders=modified_manifest_folders,
                )
                if found_apps:
                    apps_set.update(found_apps)

                if found_targets:
                    remaining_targets = tuple(t for t in active_targets if t not in found_targets)
                    if not remaining_targets:
                        LOGGER.debug('=> Stop iteration sub dirs of %s since it has apps', cur_root)
                        continue
                else:
                    remaining_targets = active_targets

                for child_root, child_abs in reversed(subdirs):
                    stack.append((child_root, child_abs, remaining_targets))

        return sorted(apps_set)
    finally:
        if lines_token is not None:
            _SDKCONFIG_LINES_CACHE.reset(lines_token)


def _find_apps(
    path: str,
    target: str,
    *,
    app_cls: t.Type[App] = CMakeApp,
    args: FindArguments,
) -> t.List[App]:
    LOGGER.debug(
        'Looking for %s apps in %s%s with target %s',
        app_cls.__name__,
        path,
        ' recursively' if args.recursive else '',
        target,
    )
    return _find_apps_multi([path], [target], app_cls=app_cls, args=args)
