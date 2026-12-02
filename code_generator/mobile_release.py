"""Release settings of the generated Expo app (Issue #987): mobile/app.json and mobile/eas.json.

Built from the optional keys of `x-generator.mobile` (validated by validate.py). Every key is optional and an
absent key is left out of both files, so a schema that sets only `enabled: true` gets the same development
app as before: no Expo account link, no update checks, no development-client dependency.

What never comes from the schema:
- the display name: mobile/app.config.js takes it from NEXT_PUBLIC_APP_TITLE when the app is bundled, the
  variable that also names the Web app (lib/site-config.ts);
- build numbers (`ios.buildNumber`, `android.versionCode`): eas.json sets `cli.appVersionSource: remote` and
  `autoIncrement` on the production profile, so EAS numbers the builds;
- signing keys and store credentials: they are secrets, managed by EAS or by hand.

See docs/knowledge/mobile-executable.md.
"""
from __future__ import annotations

import json
import re

DEFAULT_APP_NAME = 'Generated App'
DEFAULT_VERSION = '1.0.0'

# Where generate.py copies the icon and splash images, relative to mobile/.
ICON_ASSET = 'assets/icon.png'
SPLASH_ASSET = 'assets/splash.png'

_DEFAULT_SPLASH_BACKGROUND = '#ffffff'
_DEFAULT_SPLASH_IMAGE_WIDTH = 200


def mobile_slug(settings: dict) -> str:
    """The Expo slug: `x-generator.mobile.slug`, or one derived from the default app name."""
    return settings.get('slug') or re.sub(r'[^a-z0-9]+', '-', DEFAULT_APP_NAME.lower()).strip('-')


def _updates_enabled(settings: dict) -> bool:
    return (settings.get('updates') or {}).get('enabled') is True


def mobile_dependency_flags(settings: dict) -> dict:
    """Optional packages mobile/package.json adds, each only when a setting needs it."""
    return {
        'has_dev_client': settings.get('development_client') is True,
        'has_updates': _updates_enabled(settings),
        'has_splash': 'splash' in settings,
    }


def build_app_json(settings: dict) -> dict:
    """The `expo` config of mobile/app.json."""
    slug = mobile_slug(settings)
    expo: dict = {
        'name': DEFAULT_APP_NAME,
        'slug': slug,
        'version': settings.get('version', DEFAULT_VERSION),
        'orientation': 'portrait',
        'platforms': ['ios', 'android', 'web'],
    }
    if 'icon' in settings:
        expo['icon'] = f'./{ICON_ASSET}'
    plugins: list = ['expo-secure-store', 'expo-router']
    splash = settings.get('splash')
    if splash:
        plugins.append(['expo-splash-screen', {
            'image': f'./{SPLASH_ASSET}',
            'imageWidth': splash.get('image_width', _DEFAULT_SPLASH_IMAGE_WIDTH),
            'backgroundColor': splash.get('background_color', _DEFAULT_SPLASH_BACKGROUND),
        }])
    expo['plugins'] = plugins
    expo['scheme'] = slug
    if 'ios_bundle_identifier' in settings:
        expo['ios'] = {'bundleIdentifier': settings['ios_bundle_identifier']}
    if 'android_package' in settings:
        expo['android'] = {'package': settings['android_package']}
    expo['web'] = {'bundler': 'metro'}
    eas = settings.get('eas') or {}
    if 'owner' in eas:
        expo['owner'] = eas['owner']
    if 'project_id' in eas:
        expo['extra'] = {'eas': {'projectId': eas['project_id']}}
    if _updates_enabled(settings):
        # `appVersion`: an update reaches only builds of the same `version`. EAS's autoIncrement does not
        # support the `nativeVersion` policy.
        expo['runtimeVersion'] = {'policy': 'appVersion'}
        expo['updates'] = {'url': f"https://u.expo.dev/{eas['project_id']}"}
    return {'expo': expo}


def build_eas_json(settings: dict) -> dict:
    """mobile/eas.json: build profiles `development` (with development_client only), `preview` and `production`."""
    urls = settings.get('api_base_url') or {}
    updates = _updates_enabled(settings)

    def profile(name: str, base: dict) -> dict:
        out = dict(base)
        if updates:
            out['channel'] = name
        if name in urls:
            out['env'] = {'EXPO_PUBLIC_API_BASE_URL': urls[name]}
        return out

    build: dict = {}
    if settings.get('development_client') is True:
        build['development'] = profile('development', {'developmentClient': True, 'distribution': 'internal'})
    build['preview'] = profile('preview', {'distribution': 'internal', 'android': {'buildType': 'apk'}})
    build['production'] = profile('production', {'autoIncrement': True})
    return {
        'cli': {'version': '>= 12.0.0', 'appVersionSource': 'remote'},
        'build': build,
        'submit': {'production': {}},
    }


def dump(config: dict) -> str:
    return json.dumps(config, indent=2, ensure_ascii=False) + '\n'
