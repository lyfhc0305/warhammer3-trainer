"""Record the inputs to a local build and verify an explicitly requested release tag."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from trainer_core import VERSION


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], stderr=subprocess.DEVNULL).decode('utf-8').strip()


def release_references():
    directory = (ROOT / 'reference').resolve()
    names = (ROOT / 'tools/release-references.txt').read_text(encoding='utf-8').splitlines()
    if not names or len(names) != len({name.casefold() for name in names}):
        raise ValueError('发布参考包清单为空或存在重复项')
    paths = []
    for name in names:
        relative = Path(name)
        path = directory / relative
        if (relative.anchor or '..' in relative.parts or relative.as_posix() != name
                or not path.resolve().is_relative_to(directory) or path.suffix != '.pack'
                or not path.is_file()):
            raise ValueError(f'发布参考包缺失或路径错误：{name}')
        paths.append(path)
    return paths


def snapshot(tag=None, reference_dest=None):
    try:
        commit = git('rev-parse', 'HEAD')
    except (OSError, subprocess.CalledProcessError):
        commit = None
    dirty = bool(git('status', '--porcelain')) if commit else None
    if tag:
        try:
            tag_commit = git('rev-list', '-n', '1', tag)
        except (OSError, subprocess.CalledProcessError):
            tag_commit = None
        if not commit or dirty or tag != 'v' + VERSION or tag_commit != commit:
            raise ValueError('发布标签、源码版本和当前提交须一致，并使用干净的发布工作树')
    refs = release_references()
    if tag:
        tracked = set(git('ls-files', '-z', '--', 'reference').split('\0'))
        if any(p.relative_to(ROOT).as_posix() not in tracked for p in refs):
            raise ValueError('发布参考包清单含有标签未收录的文件')
    files = [ROOT / 'Build.ps1', ROOT / 'requirements-dev.txt', ROOT / 'docs/使用说明.txt',
             ROOT / 'docs/内置修改器说明.txt', *refs]
    for folder in ('src', 'tools', 'tests'):
        files.extend(p for p in (ROOT / folder).rglob('*') if p.suffix in ('.py', '.lua', '.json', '.xml', '.txt'))
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda f: f.relative_to(ROOT).as_posix()):
        digest.update(path.relative_to(ROOT).as_posix().encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
    if reference_dest:
        for path in refs:
            dest = Path(reference_dest) / path.relative_to(ROOT / 'reference')
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
    return dict(version=VERSION, commit=commit, dirty=dirty, tag=tag, source_sha256=digest.hexdigest())


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag')
    parser.add_argument('--reference-dest')
    print(json.dumps(snapshot(**vars(parser.parse_args()))))
