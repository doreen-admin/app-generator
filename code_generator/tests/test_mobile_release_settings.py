"""
Release settings of the Expo app (Issue #987): the optional keys of x-generator.mobile, mobile/app.json,
mobile/app.config.js and mobile/eas.json.

Every key is optional and an absent key is left out of the generated files, so `enabled: true` alone keeps
the development app unchanged. Runs the validator, the JSON builders (mobile_release.py) and the real
build_user_schema.py -> generate.py pipeline on tests/fixtures/mobile_entity_gate.

Run:
    cd code_generator && python3 -m pytest tests/test_mobile_release_settings.py -v
"""
import json
import shutil
from pathlib import Path

import pytest
import yaml

import cleanup
import mobile_release
from build_user_schema import build_user_schema
from generate import generate
from validate import SchemaValidationError, validate_generator_config

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'mobile_entity_gate'
PROJECT_ID = '0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b'

FULL = {
    'enabled': True,
    'slug': 'acme-orders',
    'version': '1.2.0',
    'android_package': 'com.acme.orders',
    'ios_bundle_identifier': 'com.acme.orders',
    'icon': 'assets/mobile/icon.png',
    'splash': {'image': 'assets/mobile/splash.png', 'background_color': '#112233', 'image_width': 180},
    'eas': {'project_id': PROJECT_ID, 'owner': 'acme'},
    'updates': {'enabled': True},
    'development_client': True,
    'api_base_url': {
        'development': 'http://10.0.2.2:3000',
        'preview': 'https://staging.acme.example',
        'production': 'https://orders.acme.example',
    },
}


# --- validator ---------------------------------------------------------------------------------------------

def test_full_settings_are_accepted():
    validate_generator_config({'x-generator': {'mobile': FULL}})


@pytest.mark.parametrize('patch, fragment', [
    ({'slug': 'Acme Orders'}, 'slug must be'),
    ({'version': '1.2'}, 'version must be'),
    ({'android_package': 'orders'}, 'android_package must be'),
    ({'android_package': 'com.acme.1orders'}, 'android_package must be'),
    ({'ios_bundle_identifier': 'com_acme'}, 'ios_bundle_identifier must be'),
    ({'icon': '/abs/icon.png'}, 'icon must be'),
    ({'icon': '../outside/icon.png'}, 'icon must be'),
    ({'icon': 'assets/icon.jpg'}, 'icon must be'),
    ({'splash': {'background_color': '#ffffff'}}, 'splash.image is required'),
    ({'splash': {'image': 'a.png', 'background_color': 'white'}}, 'background_color must be'),
    ({'splash': {'image': 'a.png', 'image_width': 0}}, 'image_width must be'),
    ({'splash': {'image': 'a.png', 'fit': 'cover'}}, 'unknown key'),
    ({'eas': {'project_id': 'not-a-uuid'}}, 'project_id must be'),
    ({'eas': {'owner': 'acme corp'}}, 'owner must be'),
    ({'eas': {'slug': 'x'}}, 'unknown key'),
    ({'updates': {'enabled': True}, 'eas': {'owner': 'acme'}}, 'needs x-generator.mobile.eas.project_id'),
    ({'updates': {'enabled': 'yes'}}, 'updates.enabled must be a boolean'),
    ({'development_client': 'yes'}, 'development_client must be a boolean'),
    ({'api_base_url': {'production': 'http://orders.acme.example'}}, 'must start with https://'),
    ({'api_base_url': {'preview': 'https://staging.acme.example/'}}, 'must not end with `/`'),
    ({'api_base_url': {'production': 'orders.acme.example'}}, r'must be an http\(s\) URL'),
    ({'api_base_url': {'staging': 'https://staging.acme.example'}}, 'unknown key'),
    ({'api_base_url': {'development': 'http://10.0.2.2:3000'}}, 'needs x-generator.mobile.development_client'),
    ({'api_base_url': 'https://orders.acme.example'}, 'api_base_url must be a mapping'),
])
def test_invalid_release_setting_is_rejected(patch, fragment):
    with pytest.raises(SchemaValidationError, match=fragment):
        validate_generator_config({'x-generator': {'mobile': {'enabled': True, **patch}}})


# --- builders ----------------------------------------------------------------------------------------------

def test_enabled_alone_keeps_the_development_app_json():
    assert mobile_release.build_app_json({'enabled': True}) == {'expo': {
        'name': 'Generated App',
        'slug': 'generated-app',
        'version': '1.0.0',
        'orientation': 'portrait',
        'platforms': ['ios', 'android', 'web'],
        'plugins': ['expo-secure-store', 'expo-router'],
        'scheme': 'generated-app',
        'web': {'bundler': 'metro'},
    }}


def test_enabled_alone_eas_json_has_no_development_profile_channel_or_env():
    assert mobile_release.build_eas_json({'enabled': True}) == {
        'cli': {'version': '>= 12.0.0', 'appVersionSource': 'remote'},
        'build': {
            'preview': {'distribution': 'internal', 'android': {'buildType': 'apk'}},
            'production': {'autoIncrement': True},
        },
        'submit': {'production': {}},
    }


def test_enabled_alone_adds_no_optional_dependency():
    assert mobile_release.mobile_dependency_flags({'enabled': True}) == {
        'has_dev_client': False, 'has_updates': False, 'has_splash': False,
    }


def test_full_app_json():
    expo = mobile_release.build_app_json(FULL)['expo']
    assert expo['name'] == 'Generated App'  # app.config.js overrides it from NEXT_PUBLIC_APP_TITLE
    assert expo['slug'] == expo['scheme'] == 'acme-orders'
    assert expo['version'] == '1.2.0'
    assert expo['icon'] == './assets/icon.png'
    assert expo['plugins'][-1] == ['expo-splash-screen', {
        'image': './assets/splash.png', 'imageWidth': 180, 'backgroundColor': '#112233',
    }]
    assert expo['ios'] == {'bundleIdentifier': 'com.acme.orders'}
    assert expo['android'] == {'package': 'com.acme.orders'}
    assert expo['owner'] == 'acme'
    assert expo['extra'] == {'eas': {'projectId': PROJECT_ID}}
    assert expo['runtimeVersion'] == {'policy': 'appVersion'}
    assert expo['updates'] == {'url': f'https://u.expo.dev/{PROJECT_ID}'}
    # EAS numbers the builds (appVersionSource: remote); app.json carries no build number.
    assert 'buildNumber' not in expo['ios'] and 'versionCode' not in expo['android']


def test_full_eas_json():
    build = mobile_release.build_eas_json(FULL)['build']
    assert build['development'] == {
        'developmentClient': True, 'distribution': 'internal', 'channel': 'development',
        'env': {'EXPO_PUBLIC_API_BASE_URL': 'http://10.0.2.2:3000'},
    }
    assert build['preview'] == {
        'distribution': 'internal', 'android': {'buildType': 'apk'}, 'channel': 'preview',
        'env': {'EXPO_PUBLIC_API_BASE_URL': 'https://staging.acme.example'},
    }
    assert build['production'] == {
        'autoIncrement': True, 'channel': 'production',
        'env': {'EXPO_PUBLIC_API_BASE_URL': 'https://orders.acme.example'},
    }


def test_api_url_of_one_profile_only_sets_that_profile():
    build = mobile_release.build_eas_json({'enabled': True, 'api_base_url': {'production': 'https://a.example'}})['build']
    assert 'env' not in build['preview']
    assert build['production']['env'] == {'EXPO_PUBLIC_API_BASE_URL': 'https://a.example'}


# --- generation --------------------------------------------------------------------------------------------

ICON_BYTES = b'\x89PNG\r\n\x1a\nicon'
SPLASH_BYTES = b'\x89PNG\r\n\x1a\nsplash'


def _build(tmp_path: Path, mobile: dict) -> Path:
    prisma_dir = tmp_path / 'prisma'
    prisma_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURE / 'schema.prisma', prisma_dir / 'schema.prisma')
    (tmp_path / 'assets' / 'mobile').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'assets' / 'mobile' / 'icon.png').write_bytes(ICON_BYTES)
    (tmp_path / 'assets' / 'mobile' / 'splash.png').write_bytes(SPLASH_BYTES)
    intermediate = tmp_path / 'generated_json_schema.yaml'
    build_user_schema(FIXTURE / 'json_schema.yaml', FIXTURE / 'schema.prisma', intermediate)
    schema = yaml.safe_load(intermediate.read_text())
    schema.setdefault('x-generator', {})['mobile'] = mobile
    intermediate.write_text(yaml.safe_dump(schema))
    generate(str(intermediate), str(tmp_path))
    return tmp_path


@pytest.fixture(scope='module')
def out_full(tmp_path_factory):
    return _build(tmp_path_factory.mktemp('mobile_release_full'), FULL)


@pytest.fixture(scope='module')
def out_plain(tmp_path_factory):
    return _build(tmp_path_factory.mktemp('mobile_release_plain'), {'enabled': True})


def test_generated_files_match_the_builders(out_full):
    mobile = out_full / 'mobile'
    assert json.loads((mobile / 'app.json').read_text()) == mobile_release.build_app_json(FULL)
    assert json.loads((mobile / 'eas.json').read_text()) == mobile_release.build_eas_json(FULL)
    assert (mobile / 'assets' / 'icon.png').read_bytes() == ICON_BYTES
    assert (mobile / 'assets' / 'splash.png').read_bytes() == SPLASH_BYTES
    deps = json.loads((mobile / 'package.json').read_text())['dependencies']
    assert {'expo-dev-client', 'expo-updates', 'expo-splash-screen'} <= set(deps)


def test_plain_generation_has_no_release_extras(out_plain):
    mobile = out_plain / 'mobile'
    assert json.loads((mobile / 'app.json').read_text()) == mobile_release.build_app_json({'enabled': True})
    assert json.loads((mobile / 'eas.json').read_text()) == mobile_release.build_eas_json({'enabled': True})
    assert not (mobile / 'assets').exists()
    deps = json.loads((mobile / 'package.json').read_text())['dependencies']
    assert not {'expo-dev-client', 'expo-updates', 'expo-splash-screen'} & set(deps)


def test_display_name_comes_from_next_public_app_title(out_plain):
    mobile = out_plain / 'mobile'
    config = (mobile / 'app.config.js').read_text()
    assert 'name: process.env.NEXT_PUBLIC_APP_TITLE || config.name' in config
    assert "Constants.expoConfig?.name || \"Generated App\"" in (mobile / 'lib' / 'nav.ts').read_text()
    login = (mobile / 'app' / 'login.tsx').read_text()
    assert '{APP_TITLE}' in login and 'Generated App' not in login


def test_missing_image_fails_generation(tmp_path):
    with pytest.raises(SchemaValidationError, match='does not exist'):
        _build(tmp_path, {'enabled': True, 'icon': 'assets/mobile/missing.png'})


def test_dropping_the_icon_removes_the_copied_image(tmp_path):
    out = _build(tmp_path, {'enabled': True, 'icon': 'assets/mobile/icon.png'})
    assert (out / 'mobile' / 'assets' / 'icon.png').exists()
    _build(out, {'enabled': True})
    assert not (out / 'mobile' / 'assets' / 'icon.png').exists()


def test_cleanup_removes_the_copied_images(tmp_path, monkeypatch):
    out = _build(tmp_path, FULL)
    monkeypatch.setattr(cleanup, '_MANIFEST_FRESH_THRESHOLD_S', 0)
    assert cleanup._clean_from_manifest(out) is True
    assert not (out / 'mobile' / 'assets' / 'icon.png').exists()
    assert not (out / 'mobile' / 'eas.json').exists()
    assert not (out / 'mobile' / 'app.config.js').exists()
    # The source images in the repository are not generated output.
    assert (out / 'assets' / 'mobile' / 'icon.png').exists()
