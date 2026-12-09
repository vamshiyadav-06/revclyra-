"""Bake pinned, verified embedding snapshots into the image (or any HF cache) at build time.

  python backend/scripts/bake_embedding_models.py <EMBEDDING_MODEL> <RAG_DENSE_EMBEDDING_PROFILE>

For each model the application needs (the base model and, unless it is minilm, the dense profile) this
resolves the snapshot at the registered pinned revision, downloads only the files named in the committed
SHA-256 manifest (model_manifests/), and verifies every file in full. Any mismatch fails the build, so an
image can never contain weights other than the ones the stored vectors were made with. An unregistered
EMBEDDING_MODEL (no profile) is baked unpinned with a warning, as before.

Needs only the standard library and huggingface_hub, so it runs before the backend code is copied.
"""
import sys

try:  # inside the repository
    from backend.app.services.embedding_model_loader import load_manifest, resolve_snapshot, verify_snapshot_integrity
    from backend.app.services.embedding_profiles import get_profile, manifest_path, profile_for_model
except ImportError:  # Docker build: the two modules are copied flat onto PYTHONPATH
    from embedding_model_loader import load_manifest, resolve_snapshot, verify_snapshot_integrity
    from embedding_profiles import get_profile, manifest_path, profile_for_model


def bake(profile) -> None:
    manifest_file = manifest_path(profile)
    manifest = load_manifest(manifest_file) if manifest_file is not None and manifest_file.is_file() else None
    snapshot = resolve_snapshot(profile.model, revision=profile.revision or None, manifest=manifest)
    if manifest is None:
        print(f"WARNING: {profile.model_ref} has no committed manifest; files are present but not hash-verified.")
        return
    result = verify_snapshot_integrity(snapshot, manifest, "full")
    print(f"baked {profile.model_ref}: {result['hashed_files']}/{result['files']} files SHA-256 verified")


def main(argv) -> int:
    base_model = argv[1] if len(argv) > 1 else "sentence-transformers/all-MiniLM-L6-v2"
    dense_key = argv[2] if len(argv) > 2 else "minilm"
    base = profile_for_model(base_model)
    if base is None:
        print(f"WARNING: EMBEDDING_MODEL={base_model!r} is not a registered profile; baking it unpinned.")
        resolve_snapshot(base_model)
    else:
        bake(base)
    if dense_key != "minilm":
        bake(get_profile(dense_key))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
