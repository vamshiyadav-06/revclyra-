"""Authenticate encrypted backup sets before decryption (stdlib only)."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _key(path, salt):
    value = Path(path).read_bytes().strip()
    if len(value) < 32:
        raise ValueError('Backup key must contain at least 32 bytes.')
    return hashlib.pbkdf2_hmac('sha256', value, b'RevClyra backup manifest v1\0' + bytes.fromhex(salt), 200_000)


def _canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()


def sign(manifest, key_file, files):
    manifest = Path(manifest).resolve()
    key_file = Path(key_file).resolve()
    if key_file.is_relative_to(manifest.parent):
        raise ValueError('Backup key must be outside the backup directory.')
    paths = [Path(p).resolve() for p in files]
    if not paths or any(p.parent != manifest.parent or p == key_file or not p.is_file() for p in paths):
        raise ValueError('Backup archives must be files beside the manifest.')
    if len({p.name for p in paths}) != len(paths):
        raise ValueError('Backup archive names must be unique.')
    payload = {'version': 1, 'salt': os.urandom(16).hex(),
               'files': {p.name: {'sha256': _digest(p), 'size': p.stat().st_size} for p in paths}}
    value = {'payload': payload, 'hmac_sha256': hmac.new(_key(key_file, payload['salt']), _canonical(payload), hashlib.sha256).hexdigest()}
    temporary = manifest.with_suffix(manifest.suffix + '.partial')
    with temporary.open('x', encoding='utf-8') as writer:
        os.chmod(temporary, 0o600)
        json.dump(value, writer, sort_keys=True)
    temporary.replace(manifest)


def verify(manifest, key_file, files):
    manifest = Path(manifest).resolve()
    # The caller decrypts the supplied paths after this check. Authenticate
    # those exact files, never a same-named sibling of a different supplied path.
    if any(Path(path).resolve().parent != manifest.parent for path in files):
        raise ValueError('Backup archives must be files beside the manifest.')
    if manifest.stat().st_size > 65536:
        raise ValueError('Backup manifest exceeds its size limit.')
    value = json.loads(manifest.read_text(encoding='utf-8'))
    payload = value['payload']
    if payload['version'] != 1 or len(payload['salt']) != 32:
        raise ValueError('Unsupported backup manifest.')
    signature = hmac.new(_key(key_file, payload['salt']), _canonical(payload), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, value['hmac_sha256']):
        raise ValueError('Backup authentication failed.')
    expected = {Path(p).name for p in files}
    if expected != set(payload['files']) or len(expected) != len(files):
        raise ValueError('Backup archive set does not match the manifest.')
    for name, attributes in payload['files'].items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Unsafe backup archive name.')
        path = manifest.parent / name
        if not path.resolve().is_relative_to(manifest.parent) or path.stat().st_size != attributes['size'] or not hmac.compare_digest(_digest(path), attributes['sha256']):
            raise ValueError('Backup archive authentication failed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['sign', 'verify'])
    parser.add_argument('--key-file', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    try:
        globals()[args.operation](args.manifest, args.key_file, args.files)
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, 'Backup set authentication failed; no decryption should proceed.\n')


if __name__ == '__main__':
    main()
