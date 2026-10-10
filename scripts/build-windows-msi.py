#!/usr/bin/env python3
"""Build an experimental per-user MSI from an existing, unchanged portable ZIP.

Requires wixl >= 0.106 (including wixl-data). No app compilation or downloads.
Usage: python3 scripts/build-windows-msi.py dist/RumbleRank-<build>-win64.zip
Quit the running app before installing, repairing, upgrading, or uninstalling.
"""
import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile

NS = 'http://schemas.microsoft.com/wix/2006/wi'
NAMESPACE = uuid.UUID('059d0625-f705-4af3-891d-b7cac45c8b3f')
UPGRADE_CODE = str(uuid.uuid5(NAMESPACE, 'upgrade')).upper()
ET.register_namespace('', NS)


def node(parent, tag, **attrs):
    return ET.SubElement(parent, '{' + NS + '}' + tag, attrs)


def ident(prefix, value):
    return prefix + hashlib.sha256(value.encode()).hexdigest()[:24]


def guid(value):
    return str(uuid.uuid5(NAMESPACE, value)).upper()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('zip', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--version', help='MSI product version override, for upgrade testing')
    args = parser.parse_args()
    archive = args.zip.resolve()
    output = (args.output or archive.with_suffix('.msi')).resolve()
    if output == archive:
        parser.error('output must not overwrite the portable ZIP')
    with tempfile.TemporaryDirectory(prefix='rumble-msi-') as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                path = PurePosixPath(name)
                if path.is_absolute() or '..' in path.parts or '\\' in name:
                    parser.error('unsafe archive path')
            z.extractall(work)
        roots = list(work.iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            parser.error('expected a ZIP containing one portable app directory')
        stage = roots[0]
        version = args.version or re.search(r'__version__ = "([^"]+)"', (stage / 'rumble_rank/__init__.py').read_text()).group(1)
        if not re.fullmatch(r'\d+\.\d+\.\d+', version) or any(int(v) > limit for v, limit in zip(version.split('.'), (255,255,65535))):
            parser.error('MSI version must be major.minor.patch within 255.255.65535')
        root = ET.Element('{' + NS + '}Wix')
        product = node(root, 'Product', Id=guid('product:' + version), Name='Rumble Rank', Language='1033', Version=version, Manufacturer='Rumble Rank contributors', UpgradeCode=UPGRADE_CODE)
        node(product, 'Package', InstallerVersion='500', Compressed='yes', InstallScope='perUser', Description='Rumble Rank per-user installation')
        node(product, 'MajorUpgrade', DowngradeErrorMessage='A newer Rumble Rank version is already installed.')
        node(product, 'Media', Id='1', Cabinet='app.cab', EmbedCab='yes')
        # MSI reports VersionNT=603 even on Windows 10/11; read the real build.
        build = node(product, 'Property', Id='WINDOWSBUILD')
        node(build, 'RegistrySearch', Id='OSBuild', Root='HKLM', Key=r'SOFTWARE\Microsoft\Windows NT\CurrentVersion', Name='CurrentBuildNumber', Type='raw', Win64='yes')
        node(product, 'Condition', Message='Rumble Rank requires 64-bit Windows 10 or later.').text = 'Installed OR (VersionNT64 AND WINDOWSBUILD >= 10240)'
        node(product, 'Condition', Message='This package installs for the current user only.').text = 'NOT ALLUSERS'
        node(product, 'Property', Id='ARPPRODUCTICON', Value='AppIcon')
        node(product, 'Property', Id='ARPURLINFOABOUT', Value='https://github.com/maxtepafray/RumbleRank')
        node(product, 'Icon', Id='AppIcon', SourceFile=str(stage / 'app.ico'))
        target = node(product, 'Directory', Id='TARGETDIR', Name='SourceDir')
        local = node(target, 'Directory', Id='LocalAppDataFolder')
        programs = node(local, 'Directory', Id='UserPrograms', Name='Programs')
        install = node(programs, 'Directory', Id='INSTALLFOLDER', Name='RumbleRank')
        dirs = {'.': install}
        components = []
        for path in sorted(stage.rglob('*')):
            relative = path.relative_to(stage).as_posix()
            if path.is_dir():
                dirs[relative] = node(dirs[path.parent.relative_to(stage).as_posix()], 'Directory', Id=ident('D', relative), Name=path.name)
                continue
            compid = ident('C', relative)
            comp = node(dirs[path.parent.relative_to(stage).as_posix()], 'Component', Id=compid, Guid=guid('file:' + relative), Win64='yes')
            node(comp, 'File', Id=ident('F', relative), Name=path.name, Source=str(path), DiskId='1')
            # Per-user components use HKCU key paths, including files below LocalAppData.
            node(comp, 'RegistryValue', Root='HKCU', Key='Software\\RumbleRank\\Installer', Name=compid, Type='integer', Value='1', KeyPath='yes')
            components.append(compid)
        menu = node(node(target, 'Directory', Id='ProgramMenuFolder'), 'Directory', Id='AppMenu', Name='Rumble Rank')
        comp = node(menu, 'Component', Id='Shortcuts', Guid=guid('shortcuts'), Win64='yes')
        for sid, name, arguments in [('OpenApp','Rumble Rank',''),('StopApp','Stop Rumble Rank','--stop')]:
            node(comp, 'Shortcut', Id=sid, Name=name, Target='[INSTALLFOLDER]RumbleRank.exe', Arguments=arguments, WorkingDirectory='INSTALLFOLDER', Icon='AppIcon')
        node(comp, 'RemoveFolder', Id='RemoveAppMenu', On='uninstall')
        node(comp, 'RegistryValue', Root='HKCU', Key='Software\\RumbleRank\\Installer', Name='Shortcuts', Type='integer', Value='1', KeyPath='yes')
        components.append('Shortcuts')
        feature = node(product, 'Feature', Id='Complete', Title='Rumble Rank', Level='1')
        for compid in components:
            node(feature, 'ComponentRef', Id=compid)
        node(product, 'UIRef', Id='WixUI_Minimal')
        license_text = (stage / 'LICENSE.txt').read_text().replace('\\', '\\\\').replace('{', '\\{').replace('}', '\\}').replace('\n', '\\par\n')
        (work / 'License.rtf').write_text('{\\rtf1\\ansi\n' + license_text + '}')
        wxs = work / 'app.wxs'
        ET.indent(root)
        ET.ElementTree(root).write(wxs, encoding='utf-8', xml_declaration=True)
        command = [os.environ.get('WIXL', 'wixl'), '-a', 'x64', '--ext', 'ui']
        if os.environ.get('WIXL_EXTDIR'):
            command += ['--extdir', os.environ['WIXL_EXTDIR']]
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(command + ['-o', str(output), str(wxs)], cwd=work, check=True)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        output.with_suffix('.msi.sha256').write_text(f'{digest}  {output.name}\n')
        print(f'Built {output}\nProductCode: {guid("product:" + version)}\nPortable ZIP preserved: {archive}')


if __name__ == '__main__':
    main()
