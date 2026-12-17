#!/usr/bin/env python3
"""Build and validate desktop DEB/RPM packages from the checked-in release config."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import xml.etree.ElementTree as ET


def run(args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def build(root, output, rpm):
    config = json.loads((root / 'desktop-release.json').read_text())
    name, version = config['name'], config['version']
    assert re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', name)
    assert re.fullmatch(r'\d+\.\d+\.\d+', version)
    output.mkdir(parents=True, exist_ok=True)
    tracked = run(['git', 'ls-files', '-z'], cwd=root).split('\0')
    with tempfile.TemporaryDirectory(prefix=name + '-release-') as temporary:
        stage = Path(temporary) / 'package'
        app = stage / 'usr/share' / name
        app.mkdir(parents=True)
        prefixes = ('src/', config['module'] + '/', 'data/', 'resources/', 'icons/', 'po/', 'locale/', 'man/')
        for relative in tracked:
            if not relative or not (relative.startswith(prefixes) or relative in ['README.md', 'LICENSE', 'COPYING']):
                continue
            source = root / relative
            if not source.is_file() or source.suffix in {'.pyc', '.deb', '.rpm'} or '__pycache__' in source.parts:
                continue
            source.resolve().relative_to(root.resolve())
            target = app / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if source.suffix == '.py':
                ast.parse(source.read_text(encoding='utf-8'), filename=relative)
        entry = config['entry']
        module, function = entry.split(':')
        entry_file = app / config['python_path'] / (module.replace('.', '/') + '.py')
        assert entry_file.is_file(), f'Missing entry module: {entry_file}'
        tree = ast.parse(entry_file.read_text())
        assert any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function for n in tree.body), entry
        binary = stage / 'usr/bin' / name
        binary.parent.mkdir(parents=True)
        binary.write_text('#!/usr/bin/python3\nimport sys\nfrom importlib import import_module\n'
                          + 'sys.path.insert(0, ' + repr('/usr/share/' + name + '/' + config['python_path']) + ')\n'
                          + 'sys.exit(getattr(import_module(' + repr(module) + '), ' + repr(function) + ')())\n')
        binary.chmod(0o755)
        subprocess.run(['sh', str(root / 'scripts/install-desktop-assets.sh')], cwd=root,
                       env={**os.environ, 'DESTDIR': str(stage), 'PREFIX': '/usr'}, check=True)
        for po in (root / 'po').glob('*.po'):
            language = po.stem
            if not re.fullmatch(r'[A-Za-z0-9_@.-]+', language):
                raise ValueError('Invalid locale name')
            mo = Path(temporary) / (language + '.mo')
            subprocess.run(['msgfmt', str(po), '-o', str(mo)], check=True)
            for domain in {name, config['module'], config['icon']}:
                for base in [stage / 'usr/share/locale', app / 'po', app / 'locale']:
                    dest = base / language / 'LC_MESSAGES' / (domain + '.mo')
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(mo, dest)
        icons = stage / 'usr/share/icons/hicolor/scalable/apps'
        for desktop in (stage / 'usr/share/applications').glob('*.desktop'):
            match = re.search(r'^Icon=(.+)$', desktop.read_text(), re.M)
            assert match and (icons / (match[1] + '.svg')).is_file(), desktop
            result = subprocess.run(['desktop-file-validate', str(desktop)], capture_output=True, text=True)
            if result.returncode:
                errors = [line for line in (result.stdout + result.stderr).splitlines() if ': error:' in line]
                # Preserve the existing custom application-menu group.
                assert errors and all('unregistered value "Autismappar"' in line for line in errors), result.stdout
        for icon in icons.glob('*.svg'):
            ET.parse(icon)
        control = stage / 'DEBIAN'
        control.mkdir()
        (control / 'control').write_text(f'Package: {name}\nVersion: {version}-1\nArchitecture: all\n'
                                       'Section: utils\nPriority: optional\nMaintainer: Daniel Nylander <daniel@danielnylander.se>\n'
                                       f'Depends: {config["deb_depends"]}\nHomepage: https://github.com/yeager/{name}\n'
                                       f'Description: {config["description"]}\n Desktop application with its own scalable icon and launcher assets.\n')
        (control / 'postinst').write_text('#!/bin/sh\nset -e\n'
                                        'if command -v gtk-update-icon-cache >/dev/null 2>&1; then gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true; fi\n'
                                        'if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications || true; fi\n')
        (control / 'postinst').chmod(0o755)
        deb = output / f'{name}_{version}-1_all.deb'
        subprocess.run(['dpkg-deb', '--root-owner-group', '--build', str(stage), str(deb)], check=True)
        extracted = Path(temporary) / 'verify'
        subprocess.run(['dpkg-deb', '-x', str(deb), str(extracted)], check=True)
        assert run(['dpkg-deb', '-f', str(deb), 'Version']) == version + '-1'
        for original in icons.glob('*.svg'):
            assert (extracted / original.relative_to(stage)).read_bytes() == original.read_bytes()
        assert (extracted / binary.relative_to(stage)).read_bytes() == binary.read_bytes()
        if rpm:
            top = Path(temporary) / 'rpm'
            for directory in ['BUILD', 'BUILDROOT', 'RPMS', 'SOURCES', 'SPECS', 'SRPMS']:
                (top / directory).mkdir(parents=True, exist_ok=True)
            paths = sorted('/' + str(p.relative_to(stage)) for p in (stage / 'usr').rglob('*') if p.is_file())
            assert all('\n' not in p and '%' not in p and '"' not in p for p in paths)
            spec = top / 'SPECS' / (name + '.spec')
            license_name = config.get('license', 'GPL-3.0-or-later')
            spec.write_text(f'%global __os_install_post %{{nil}}\nName: {name}\nVersion: {version}\nRelease: 1\n'
                            f'Summary: {config["description"]}\nLicense: {license_name}\nBuildArch: noarch\n'
                            f'URL: https://github.com/yeager/{name}\nRequires: {config["rpm_depends"]}\n'
                            '%description\nDesktop application with its own scalable icon and launcher assets.\n'
                            f'%install\nmkdir -p %{{buildroot}}\ncp -a "{stage}/usr" %{{buildroot}}/\n'
                            '%files\n' + '\n'.join('"' + p + '"' for p in paths) + '\n')
            subprocess.run(['rpmbuild', '--define', '_topdir ' + str(top), '-bb', str(spec)], check=True)
            package = next((top / 'RPMS/noarch').glob('*.rpm'))
            assert run(['rpm', '-qp', '--qf', '%{VERSION}', str(package)]) == version
            listed = run(['rpm', '-qpl', str(package)]).splitlines()
            assert '/' + str(binary.relative_to(stage)) in listed
            assert all('/' + str(icon.relative_to(stage)) in listed for icon in icons.glob('*.svg'))
            shutil.copy2(package, output / package.name)
        archive = output / f'{name}-{version}-source.tar.gz'
        with archive.open('wb') as stream:
            subprocess.run(['git', 'archive', '--format=tar.gz', '--prefix=' + name + '-' + version + '/', 'HEAD'], cwd=root, stdout=stream, check=True)
        with tarfile.open(archive) as source:
            assert any(n.endswith('/desktop-release.json') for n in source.getnames())
        info = {'name': name, 'version': version, 'commit': run(['git', 'rev-parse', 'HEAD'], cwd=root), 'icon': config['icon']}
        (output / 'BUILDINFO.json').write_text(json.dumps(info, indent=2) + '\n')
        files = sorted(p for p in output.iterdir() if p.is_file() and p.name != 'SHA256SUMS')
        (output / 'SHA256SUMS').write_text(''.join(hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.name + '\n' for p in files))
        print(json.dumps(info))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rpm', action='store_true')
    parser.add_argument('--output', type=Path, default=Path('dist/desktop-release'))
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    build(root, arguments.output.resolve(), arguments.rpm)
