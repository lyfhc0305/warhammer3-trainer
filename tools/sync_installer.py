"""Expose the verified installer in dist/ and retain previous copies."""
from hashlib import file_digest
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile


def sha256(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def sync_installer(release):
    release = release.resolve(strict=True)
    if release.parent.name != 'releases':
        raise ValueError('Expected dist/releases/<build>')
    dist = release.parent.parent
    info = json.loads((release / 'build-info.json').read_text(encoding='utf-8-sig'))
    version, game = info['version'], info['game_version']
    if not all(re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', v) for v in (version, game)):
        raise ValueError('Invalid build version')
    name = f'战锤3内置修改器安装器 v{version}（游戏 {game}）.exe'
    source, target = release / name, dist / name
    digest = info['exe_sha256']
    if source.is_symlink() or sha256(source) != digest:
        raise ValueError('Installer hash mismatch')

    previous = []
    for path in dist.iterdir():
        match = re.fullmatch(r'战锤3内置修改器安装器 v([0-9]+(?:\.[0-9]+)+)（游戏 ' + re.escape(game) + r'）\.exe', path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        if tuple(map(int, match[1].split('.'))) > tuple(map(int, version.split('.'))):
            print(f'保留较新版本 {path.name}')
            return
        if path != target:
            previous.append(path)

    if target.is_symlink():
        raise ValueError('Refusing to replace a link')
    replace = not target.exists() or sha256(target) != digest
    backup = None
    def archive():
        nonlocal backup
        if backup is None:
            backup = Path(tempfile.mkdtemp(prefix='previous-', dir=release.parent))
        return backup

    if replace:
        with tempfile.TemporaryDirectory(dir=dist) as tmp:
            staged = Path(tmp) / name
            shutil.copyfile(source, staged)
            if sha256(staged) != digest:
                raise ValueError('Staged copy hash mismatch')
            if target.exists():
                shutil.copy2(target, archive() / name)
            staged.replace(target)
    for path in previous:
        path.rename(archive() / path.name)
    print(f'已同步 {target}')


if __name__ == '__main__':
    sync_installer(Path(sys.argv[1]))
