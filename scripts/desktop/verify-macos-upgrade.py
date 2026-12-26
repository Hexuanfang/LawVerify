'''Verify replacement and rollback with two mounted, unsigned test images in a disposable workspace.'''
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

arch, expected, directory = sys.argv[1:]
machine = {'arm64': 'arm64', 'x64': 'x86_64'}[arch]
assert platform.machine() == machine
work = Path(directory).resolve()
assert work.is_relative_to(Path.cwd() / '.work/app')
out = work / 'verification'
out.mkdir()
mount = work / 'mounted'
mount.mkdir()
installed = work / 'Applications' / 'LawVerify.app'
installed.parent.mkdir()
workspace, stage = work / 'workspace', work / 'staging'
workspace.mkdir()
stage.mkdir()
case = 'mac-upgrade-smoke'
name = f'LawVerify-Mac-0.4.1-{arch}-unsigned.dmg'
report = {'architecture': machine, 'stages': [], 'images': {}}

def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def system(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True, timeout=300).stdout.strip()

def inspect(path):
    system('codesign', '--verify', '--deep', '--strict', path)
    native = path / 'Contents/MacOS/lawverify-desktop'
    assert system('lipo', '-archs', native) == machine
    assert system('/usr/libexec/PlistBuddy', '-c', 'Print CFBundleShortVersionString', path / 'Contents/Info.plist') == '0.4.1'
    return sha(native)

def copy_image(label):
    source = work / label / name
    checksum, filename = source.with_suffix('.dmg.sha256').read_text('ascii').split()
    assert filename == name and sha(source) == checksum
    if label == 'current':
        assert checksum == expected
    system('hdiutil', 'verify', source)
    system('hdiutil', 'attach', source, '-readonly', '-nobrowse', '-mountpoint', mount)
    try:
        target = work / (label + '.app')
        system('ditto', mount / 'LawVerify.app', target)
    finally:
        system('hdiutil', 'detach', mount)
    report['images'][label] = {'image': checksum, 'executable': inspect(target)}
    return target

def check_case(label, create=False):
    bundle = installed / 'Contents/Resources/local-evidence-cpu'
    interpreter = bundle / 'parsing/docling-cpu/runtime/bin/python3'
    process = [str(interpreter), '-I', '-B', '-X', 'utf8', '-u', '-c',
               "import os,runpy,sys; sys.path.insert(0,os.getcwd()); runpy.run_module('desktop_backend',run_name='__main__')",
               'workspace', str(workspace), str(stage)]
    env = {key: os.environ[key] for key in ('PATH', 'TMPDIR', 'HOME') if key in os.environ}
    env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', LAWVERIFY_REVIEW_EXECUTION='candidate',
               LAWVERIFY_MODEL_CACHE_DIR=str(work / 'model-cache'),
               LOCAL_EVIDENCE_OCR_CACHE_DIR=str(work / 'ocr-cache'))
    with (out / (label + '.log')).open('w') as errors, subprocess.Popen(
            process, cwd=bundle, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True, encoding='utf8', env=env) as child:
        def call(op, **args):
            child.stdin.write(json.dumps({'op': op, 'protocolVersion': 1, **args}, ensure_ascii=False) + chr(10))
            child.stdin.flush()
            reply = child.stdout.readline()
            if not reply:
                raise RuntimeError(f'{label}: backend closed before {op}; see {label}.log')
            return json.loads(reply)['result']
        try:
            if create:
                assert call('listWorkspaceCases') == []
                (stage / 'input-1.bin').write_bytes(b'synthetic upgrade document')
                blob = call('storeWorkspaceBlob', caseId=case, file='input-1.bin')
                snapshot = {'schemaVersion': 1, 'id': case, 'name': 'Synthetic upgrade case',
                            'documents': [{'id': 'draft', 'documentType': '民事起诉状', 'file': {'hash': blob, 'name': 'draft.docx'}, 'items': []}],
                            'materials': []}
                assert call('saveDocumentProjection', caseId=case, revision=0, snapshot=snapshot) == 1
            latest = call('loadWorkspaceCase', caseId=case)
            assert latest['revision'] == 1 and latest['snapshot']['id'] == case
            digest = latest['snapshot']['documents'][0]['file']['hash']
            assert sha(workspace / 'blobs' / digest) == digest
            history = sha(workspace / 'cases' / case / '1.json')
            if report['stages']:
                assert history == report['stages'][0]['snapshot'] and digest == report['stages'][0]['original']
            report['stages'].append({'stage': label, 'snapshot': history, 'original': digest, 'executable': inspect(installed)})
            print('PASS', label, flush=True)
        finally:
            child.stdin.close()
            assert child.wait(timeout=30) == 0

previous = copy_image('previous')
current = copy_image('current')
assert report['images']['previous']['executable'] != report['images']['current']['executable']
previous.rename(installed)
check_case('initial', create=True)
for label, staged, backup in [('upgrade', current, previous), ('rollback', previous, current), ('return', current, previous)]:
    installed.rename(backup)
    try:
        staged.rename(installed)
        check_case(label)
    except BaseException:
        if installed.exists():
            installed.rename(staged)
        backup.rename(installed)
        raise
assert [step['executable'] for step in report['stages']] == [report['images'][label]['executable'] for label in ('previous', 'current', 'previous', 'current')]
report['pass'] = True
(out / 'upgrade.json').write_text(json.dumps(report, indent=2), encoding='utf8')
