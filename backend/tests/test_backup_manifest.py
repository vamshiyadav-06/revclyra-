import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('backup_manifest', Path(__file__).resolve().parents[2] / 'scripts/production/backup_manifest.py')
manifest_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest_module)


@pytest.fixture
def archives(tmp_path):
    key = tmp_path / 'private.key'
    key.write_bytes(b'synthetic-backup-key-' * 3)
    folder = tmp_path / 'backups'
    folder.mkdir()
    files = [folder / name for name in ('database.enc', 'documents.enc', 'generated.enc')]
    for n, file in enumerate(files):
        file.write_bytes(b'synthetic-encrypted-content' + bytes([n]))
    manifest = folder / 'set.manifest.json'
    manifest_module.sign(manifest, key, files)
    return manifest, key, files


def test_backup_set_round_trip(archives):
    manifest_module.verify(*archives)


@pytest.mark.parametrize('tamper', ['ciphertext', 'manifest', 'key', 'missing', 'subset', 'same_name_outside_directory'])
def test_authentication_rejects_modified_or_incomplete_backup_before_decryption(archives, tamper):
    manifest, key, files = archives
    if tamper == 'ciphertext':
        files[0].write_bytes(b'changed')
    elif tamper == 'manifest':
        data = json.loads(manifest.read_text())
        data['payload']['files'][files[0].name]['size'] += 1
        manifest.write_text(json.dumps(data))
    elif tamper == 'key':
        key.write_bytes(b'wrong-key-' * 8)
    elif tamper == 'missing':
        files[0].unlink()
    elif tamper == 'same_name_outside_directory':
        outside = manifest.parent.parent / files[0].name
        outside.write_bytes(b'unauthenticated ciphertext with an authenticated basename')
        files = [outside, *files[1:]]
    else:
        files = files[:1]
    with pytest.raises((ValueError, OSError)):
        manifest_module.verify(manifest, key, files)


def test_signing_requires_key_separation(archives):
    manifest, _, files = archives
    key = manifest.parent / 'unsafe.key'
    key.write_bytes(b'x' * 32)
    with pytest.raises(ValueError, match='outside'):
        manifest_module.sign(manifest, key, files)
