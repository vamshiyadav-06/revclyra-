"""Authenticate encrypted backup sets before decryption (stdlib only)."""
import argparse
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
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


def sign(manifest, key_file, files, details=None):
    manifest = Path(manifest).resolve()
    key_file = Path(key_file).resolve()
    if key_file.is_relative_to(manifest.parent):
        raise ValueError('Backup key must be outside the backup directory.')
    paths = [Path(p).resolve() for p in files]
    if not paths or any(p.parent != manifest.parent or p == key_file or not p.is_file() for p in paths):
        raise ValueError('Backup archives must be files beside the manifest.')
    if len({p.name for p in paths}) != len(paths):
        raise ValueError('Backup archive names must be unique.')
    payload = {'version': 1, 'salt': os.urandom(16).hex(), 'details': details or {},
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
    return payload.get('details', {})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['sign', 'verify'])
    parser.add_argument('--key-file', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--release', default='', help='sign: application release that was running')
    parser.add_argument('--schema-revision', default='', help='sign: database migration revision in the dump')
    parser.add_argument('--before-release', default='', help='sign: release about to be installed')
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    try:
        if args.operation == 'sign':
            details = {'created_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'release': args.release,
                       'schema_revision': args.schema_revision, 'before_release': args.before_release}
            sign(args.manifest, args.key_file, args.files, details)
        else:
            # Printed only after authentication; sets signed before 2026-12-29 have no details.
            print(json.dumps(verify(args.manifest, args.key_file, args.files), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, 'Backup set authentication failed; no decryption should proceed.\n')


if __name__ == '__main__':
    main()
