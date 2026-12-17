# SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
# SPDX-License-Identifier: Apache-2.0

import os
import sys
from pathlib import Path
from typing import Literal

from conftest import create_project
from pydantic import Field

from idf_build_apps.app import CMakeApp
from idf_build_apps.args import FindArguments
from idf_build_apps.constants import BuildStatus
from idf_build_apps.finder import _find_apps
from idf_build_apps.finder import _find_apps_multi
from idf_build_apps.finder import find_app_configs
from idf_build_apps.manifest.manifest import Manifest
from idf_build_apps.utils import BaseModel


def _collect_per_target(paths, targets, *, app_cls=CMakeApp, args):
    apps = set()
    for target in targets:
        for path in paths:
            apps.update(_find_apps(path, target, app_cls=app_cls, args=args))
    return sorted(apps)


def test_nested_app_under_disabled_parent_multi_target(tmp_path):
    create_project('parent_app', tmp_path)
    create_project('prebuilt', tmp_path / 'parent_app')

    manifest_file = tmp_path / 'manifest.yml'
    manifest_file.write_text(
        """
parent_app:
  enable:
    - if: IDF_TARGET == "esp32"
parent_app/prebuilt:
  enable:
    - if: IDF_TARGET in ["esp32", "esp32s2", "esp32c3"]
""",
        encoding='utf8',
    )

    targets = ['esp32', 'esp32s2', 'esp32c3']
    args = FindArguments(
        paths=[str(tmp_path)],
        target='all',
        recursive=True,
        manifest_files=[str(manifest_file)],
        manifest_rootpath=str(tmp_path),
    )

    multi_apps = _find_apps_multi([str(tmp_path)], targets, args=args)
    expected_apps = _collect_per_target([str(tmp_path)], targets, args=args)
    assert multi_apps == expected_apps

    found_pairs = {(os.path.basename(app.app_dir), app.target) for app in multi_apps}
    assert found_pairs == {
        ('parent_app', 'esp32'),
        ('prebuilt', 'esp32s2'),
        ('prebuilt', 'esp32c3'),
    }

    # With include_disabled_apps=True, parent_app is included for all targets so prebuilt is pruned for all
    args_disabled = FindArguments(
        paths=[str(tmp_path)],
        target='all',
        recursive=True,
        manifest_files=[str(manifest_file)],
        manifest_rootpath=str(tmp_path),
        include_disabled_apps=True,
    )
    multi_disabled = _find_apps_multi([str(tmp_path)], targets, args=args_disabled)
    expected_disabled = _collect_per_target([str(tmp_path)], targets, args=args_disabled)
    assert multi_disabled == expected_disabled
    assert {(os.path.basename(app.app_dir), app.target) for app in multi_disabled} == {
        ('parent_app', 'esp32'),
        ('parent_app', 'esp32s2'),
        ('parent_app', 'esp32c3'),
    }
    by_target = {app.target: app for app in multi_disabled}
    assert by_target['esp32'].build_status == BuildStatus.SHOULD_BE_BUILT
    assert by_target['esp32s2'].build_status == BuildStatus.DISABLED
    assert by_target['esp32c3'].build_status == BuildStatus.DISABLED


def test_sdkconfig_unmodified_no_write_and_expansion(tmp_path, monkeypatch):
    create_project('plain_app', tmp_path)
    (tmp_path / 'plain_app' / 'sdkconfig.defaults').write_text('CONFIG_FOO=y\n# $UNSET_ENV_VAR\n', encoding='utf8')
    (tmp_path / 'plain_app' / 'sdkconfig.ci.plain').write_text('CONFIG_BAR=1\n', encoding='utf8')

    args_plain = FindArguments(
        paths=[str(tmp_path / 'plain_app')],
        target='esp32',
        config_rules=['sdkconfig.ci.*='],
    )
    plain_apps = _find_apps_multi([str(tmp_path / 'plain_app')], ['esp32'], args=args_plain)
    assert len(plain_apps) == 1
    assert not (tmp_path / 'plain_app' / 'expanded_sdkconfig_files').exists()
    assert plain_apps[0].sdkconfig_files == [
        str(tmp_path / 'plain_app' / 'sdkconfig.defaults'),
        str(tmp_path / 'plain_app' / 'sdkconfig.ci.plain'),
    ]

    # Env var expansion + target-specific copy + TEST_COMPONENTS/TEST_GROUPS stripping
    create_project('exp_app', tmp_path)
    (tmp_path / 'exp_app' / 'sdkconfig.defaults').write_text(
        'TEST_COMPONENTS=my_comp\nTEST_GROUPS=ci\nCONFIG_BAZ=1\n',
        encoding='utf8',
    )
    (tmp_path / 'exp_app' / 'sdkconfig.ci.env').write_text('CONFIG_IDF_TARGET=${EXP_TARGET}\n', encoding='utf8')
    (tmp_path / 'exp_app' / 'sdkconfig.ci.env.esp32').write_text('CONFIG_ESP32_ONLY=y\n', encoding='utf8')
    monkeypatch.setenv('EXP_TARGET', 'esp32')

    args_exp = FindArguments(
        paths=[str(tmp_path / 'exp_app')],
        target='all',
        config_rules=['sdkconfig.ci.*='],
    )
    exp_apps = _find_apps_multi([str(tmp_path / 'exp_app')], ['esp32', 'esp32s2'], args=args_exp)
    assert len(exp_apps) == 1
    assert exp_apps[0].target == 'esp32'
    assert exp_apps[0].cmake_vars == {'TEST_COMPONENTS': 'my_comp'}
    expanded_dir = tmp_path / 'exp_app' / 'expanded_sdkconfig_files' / 'build'
    assert (expanded_dir / 'sdkconfig.defaults').read_text(encoding='utf8') == 'CONFIG_BAZ=1\n'
    assert (expanded_dir / 'sdkconfig.ci.env').read_text(encoding='utf8') == 'CONFIG_IDF_TARGET=esp32\n'
    assert (expanded_dir / 'sdkconfig.ci.env.esp32').exists()


def test_sdkconfig_cwd_precedence(tmp_path, monkeypatch):
    cwd_dir = tmp_path / 'cwd'
    cwd_dir.mkdir()
    (cwd_dir / 'sdkconfig.defaults').write_text('CONFIG_IDF_TARGET="esp32s2"\n', encoding='utf8')

    create_project('my_app', tmp_path)
    (tmp_path / 'my_app' / 'sdkconfig.defaults').write_text('CONFIG_IDF_TARGET="esp32c3"\n', encoding='utf8')

    monkeypatch.chdir(cwd_dir)
    assert find_app_configs(str(tmp_path / 'my_app'), target='esp32s2') == [(None, '')]
    assert find_app_configs(str(tmp_path / 'my_app'), target='esp32c3') == []

    args = FindArguments(paths=[str(tmp_path / 'my_app')], target='all')
    apps = _find_apps_multi([str(tmp_path / 'my_app')], ['esp32s2', 'esp32c3'], args=args)
    assert len(apps) == 1
    assert apps[0].target == 'esp32s2'
    assert apps[0].sdkconfig_files == [os.path.abspath(str(cwd_dir / 'sdkconfig.defaults'))]


def test_sdkconfig_raw_cache_does_not_cache_expanded_env(tmp_path, monkeypatch):
    create_project('env_app', tmp_path)
    (tmp_path / 'env_app' / 'sdkconfig.defaults').write_text('CONFIG_DYN="${DYN_VAL}"\n', encoding='utf8')

    class EnvMutatingApp(CMakeApp):
        build_system: Literal['env_mutating'] = 'env_mutating'  # type: ignore

        def _initialize_hook(self, **kwargs):
            os.environ['DYN_VAL'] = self.target

    monkeypatch.delenv('DYN_VAL', raising=False)
    try:
        args = FindArguments(
            paths=[str(tmp_path / 'env_app')],
            target='all',
            build_system=EnvMutatingApp,
            build_dir='build_@t',
        )
        apps = _find_apps_multi([str(tmp_path / 'env_app')], ['esp32', 'esp32c3'], app_cls=EnvMutatingApp, args=args)
        assert len(apps) == 2
        by_target = {app.target: app for app in apps}
        assert Path(by_target['esp32'].sdkconfig_files[0]).read_text(encoding='utf8') == 'CONFIG_DYN="esp32"\n'
        assert Path(by_target['esp32c3'].sdkconfig_files[0]).read_text(encoding='utf8') == 'CONFIG_DYN="esp32c3"\n'
    finally:
        os.environ.pop('DYN_VAL', None)


def test_app_eq_hash_lt_chdir_home_exclude_placeholders(tmp_path, monkeypatch):
    dir1 = tmp_path / 'd1'
    dir2 = tmp_path / 'd2'
    (dir1 / 'app').mkdir(parents=True)
    (dir2 / 'app').mkdir(parents=True)

    # os.chdir() invalidates relative path cache
    monkeypatch.chdir(dir1)
    a_rel = CMakeApp('app', 'esp32')
    a_abs = CMakeApp(str(dir1 / 'app'), 'esp32')
    assert a_rel == a_abs
    assert hash(a_rel) == hash(a_abs)
    monkeypatch.chdir(dir2)
    assert a_rel != a_abs
    assert len({a_rel, a_abs}) == 2

    # HOME change invalidates '~' cache
    home1 = tmp_path / 'home1'
    home2 = tmp_path / 'home2'
    (home1 / 'proj').mkdir(parents=True)
    (home2 / 'proj').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home1))
    h_tilde = CMakeApp('~/proj', 'esp32')
    h_abs = CMakeApp(str(home1 / 'proj'), 'esp32')
    assert h_tilde == h_abs
    assert hash(h_tilde) == hash(h_abs)
    monkeypatch.setenv('HOME', str(home2))
    assert h_tilde != h_abs
    assert len({h_tilde, h_abs}) == 2

    # Placeholders in build_dir / size_json_filename
    p1 = CMakeApp(str(dir1 / 'app'), 'esp32', build_dir='build_@t_@n', size_json_filename='size_@t.json')
    p2 = CMakeApp(str(dir1 / 'app'), 'esp32', build_dir='build_esp32_app', size_json_filename='size_esp32.json')
    p_no_size = CMakeApp(str(dir1 / 'app'), 'esp32', build_dir='build_@t_@n')
    assert p1 == p2
    assert hash(p1) == hash(p2)
    assert not (p1 < p2)
    assert not (p2 < p1)
    assert p_no_size < p1

    # exclude=True fields and sibling BaseModel subclasses
    class ModelA(BaseModel):
        name: str
        secret: str = Field(default='a', exclude=True)

    class ModelB(BaseModel):
        name: str
        extra: str = 'x'
        secret: str = Field(default='a', exclude=True)
        __EQ_IGNORE_FIELDS__ = ['extra']

    ma1 = ModelA(name='same', secret='s1')
    ma2 = ModelA(name='same', secret='s2')
    assert ma1 == ma2
    assert hash(ma1) == hash(ma2)
    assert not (ma1 < ma2)

    mb1 = ModelB(name='same', extra='x1', secret='s1')
    mb2 = ModelB(name='same', extra='x2', secret='s2')
    assert mb1 == mb2
    assert hash(mb1) == hash(mb2)
    assert ma1 != mb1


def test_scandir_oserror_symlink_dotfile_parity(tmp_path):
    create_project('real_app', tmp_path)
    (tmp_path / 'real_app' / '.sdkconfig.ci.dot').touch()
    (tmp_path / 'real_app' / 'sdkconfig.ci.norm').touch()
    (tmp_path / 'real_app' / 'sdkconfig.ci.skip').touch()
    os.symlink(tmp_path / 'real_app' / 'sdkconfig.ci.norm', tmp_path / 'real_app' / 'sdkconfig.ci.link')
    os.symlink('/nonexistent/sdkconfig.ci.broken', tmp_path / 'real_app' / 'sdkconfig.ci.broken')
    os.symlink('/nonexistent/literal_broken', tmp_path / 'real_app' / 'sdkconfig.literal_broken')
    (tmp_path / 'real_app' / 'subcfg').mkdir()
    (tmp_path / 'real_app' / 'subcfg' / 'sdkconfig.ci.nested').touch()

    # Symlinked directory should NOT be descended into (followlinks=False parity)
    outside = tmp_path / 'outside'
    outside.mkdir()
    create_project('sym_target_app', outside)
    scan_root = tmp_path / 'scan_root'
    scan_root.mkdir()
    create_project('inside_app', scan_root)
    os.symlink(outside / 'sym_target_app', scan_root / 'linked_app')

    # Unreadable directory should be skipped gracefully
    unreadable = scan_root / 'unreadable'
    unreadable.mkdir()
    unreadable_chmod = False
    if hasattr(os, 'geteuid') and os.geteuid() != 0 and sys.platform != 'win32':
        os.chmod(unreadable, 0o000)
        unreadable_chmod = True

    try:
        args_cfg = FindArguments(
            paths=[str(tmp_path / 'real_app')],
            target='esp32',
            recursive=True,
            config_rules=[
                'sdkconfig.ci.*=',
                'sdkconfig.literal_broken=broken',
                '.sdkconfig.ci.*=',
                'subcfg/sdkconfig.ci.*=',
                '!sdkconfig.ci.skip',
            ],
        )
        assert _find_apps_multi([str(tmp_path / 'real_app')], ['esp32'], args=args_cfg) == _collect_per_target(
            [str(tmp_path / 'real_app')], ['esp32'], args=args_cfg
        )

        args_tree = FindArguments(paths=[str(scan_root)], target='all', recursive=True)
        multi_tree = _find_apps_multi([str(scan_root)], ['esp32', 'esp32s2'], args=args_tree)
        expected_tree = _collect_per_target([str(scan_root)], ['esp32', 'esp32s2'], args=args_tree)
        assert multi_tree == expected_tree
        assert {os.path.basename(app.app_dir) for app in multi_tree} == {'inside_app'}

        # Nonexistent path returns empty without raising
        assert _find_apps_multi([str(tmp_path / 'does_not_exist')], ['esp32'], args=args_tree) == []
    finally:
        if unreadable_chmod:
            os.chmod(unreadable, 0o755)


def test_custom_app_cls_hook_preservation(tmp_path):
    create_project('app1', tmp_path)
    hook_calls = []

    class CustomHookApp(CMakeApp):
        build_system: Literal['custom_hook'] = 'custom_hook'  # type: ignore

        def _initialize_hook(self, **kwargs):
            hook_calls.append((self.app_dir, self.target, self.config_name))

        @property
        def supported_targets(self):
            return ['esp32']

        def check_should_build(self, **kwargs):
            super().check_should_build(**kwargs)
            if self.target == 'esp32':
                self.build_comment = 'custom_hook_checked'

    args = FindArguments(
        paths=[str(tmp_path)],
        target='all',
        recursive=True,
        build_system=CustomHookApp,
    )
    hook_calls.clear()
    apps = _find_apps_multi([str(tmp_path)], ['esp32', 'esp32s2'], app_cls=CustomHookApp, args=args)
    assert len(apps) == 1
    assert apps[0].target == 'esp32'
    assert apps[0].build_comment == 'custom_hook_checked'
    # App.__init__ must NOT have been bypassed for esp32s2 either
    assert len(hook_calls) == 2
    assert {t for _, t, _ in hook_calls} == {'esp32', 'esp32s2'}


def test_manifest_env_var_isolation_between_loads(tmp_path, monkeypatch):
    create_project('app1', tmp_path)
    manifest_file = tmp_path / 'manifest.yml'
    manifest_file.write_text(
        """
app1:
  enable:
    - if: IDF_TARGET == "esp32" or (TEST_GATE == "1" and IDF_TARGET == "esp32s2")
""",
        encoding='utf8',
    )

    monkeypatch.setenv('TEST_GATE', '0')
    m1 = Manifest.from_files([manifest_file], root_path=tmp_path)
    assert m1.enable_build_targets('app1') == ['esp32']

    monkeypatch.setenv('TEST_GATE', '1')
    m2 = Manifest.from_files([manifest_file], root_path=tmp_path)
    assert m2.enable_build_targets('app1') == ['esp32', 'esp32s2']
