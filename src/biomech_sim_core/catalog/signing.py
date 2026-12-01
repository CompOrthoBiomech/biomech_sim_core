"""Signed releases (ADR-0016): tamper-evident records of what a release cites.

A release *manifest* is the canonical JSON of a release and every record it cites:
the member artifacts (plus their upstream when the release pins it), the activities
that made them, the agents and workflow runs of those activities, and their software
environments. Artifacts are content-addressed, so the manifest pins the bytes too.
Signing the manifest with an SSH key (`ssh-keygen -Y sign`) therefore vouches for
the whole release in one signature.

Signing proves the records have not changed since someone signed them, and who
signed. It does not prove the results are correct.

Verification needs only OpenSSH and the study's `allowed_signers` file, so a
reviewer without catalog access can check an exported manifest:

    ssh-keygen -Y verify -f allowed_signers -I <signer> -n biomech-sim-release \\
        -s <release>.manifest.json.sig < <release>.manifest.json

Mutable fields (artifact `labels`, tombstones) are left out of the manifest, so
relabelling or GC never invalidates a signature. GC never evicts released bytes anyway.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..models import Release, ReleaseSignature
from ..models.common import canonical_json, digest_bytes
from .memory import InMemoryCatalog

#: SSH signature namespace: a signature made for releases cannot be replayed as,
#: e.g., a git commit signature, and vice versa.
NAMESPACE = "biomech-sim-release"
MANIFEST_FORMAT = "biomech-sim-release-manifest/1"


class SignatureError(ValueError):
    """A release signature does not verify (manifest changed, bad signature, or
    a signer not in allowed_signers)."""


def release_manifest(catalog: InMemoryCatalog, release: Release) -> dict[str, Any]:
    """Everything a release cites, as JSON-safe data in a deterministic order."""
    ids = set(release.artifact_ids)
    if release.pin_upstream:
        for a in release.artifact_ids:
            ids |= catalog.upstream(a)
    artifacts = [catalog.artifacts[a] for a in ids]
    activities = {a.generated_by: catalog.activities[a.generated_by] for a in artifacts if a.generated_by is not None}
    run_ids = {act.workflow_run_id for act in activities.values() if act.workflow_run_id}
    env_ids = {act.environment_id for act in activities.values() if act.environment_id}
    agent_ids = {act.agent_id for act in activities.values() if act.agent_id}

    def dump(models, exclude=None):
        rows = [m.model_dump(mode="json", exclude=exclude) for m in models]
        return sorted(rows, key=lambda r: str(r["id"]))

    return {
        "format": MANIFEST_FORMAT,
        "release": {
            "id": str(release.id),
            "study_id": str(release.study_id),
            "name": release.name,
            "description": release.description,
            "pin_upstream": release.pin_upstream,
            "created_at": release.created_at.isoformat(),
            "artifact_ids": sorted(str(a) for a in release.artifact_ids),
        },
        "artifacts": dump(artifacts, exclude={"labels"}),
        "activities": dump(activities.values()),
        "workflow_runs": dump(catalog.workflow_runs[r] for r in run_ids),
        "environments": dump(catalog.environments[e] for e in env_ids),
        "agents": dump(catalog.agents[a] for a in agent_ids if a in catalog.agents),
    }


def manifest_bytes(catalog: InMemoryCatalog, release: Release) -> bytes:
    return canonical_json(release_manifest(catalog, release))


def _ssh_keygen() -> str:
    exe = shutil.which("ssh-keygen")
    if exe is None:
        raise RuntimeError("ssh-keygen (OpenSSH >= 8.2) is needed to sign or verify releases")
    return exe


def _run(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([_ssh_keygen(), *args], input=stdin, capture_output=True, check=False)


def key_fingerprint(key_path: Path | str) -> str:
    """SHA256 fingerprint of an SSH key (private or .pub)."""
    proc = _run(["-l", "-E", "sha256", "-f", str(key_path)])
    if proc.returncode != 0:
        raise SignatureError(proc.stderr.decode().strip())
    return proc.stdout.decode().split()[1]


def sign_release(catalog: InMemoryCatalog, release: Release, key_path: Path | str, signer: str) -> ReleaseSignature:
    """Sign a release's manifest with an SSH key (ssh-agent is used if the key is
    passphrase-protected and loaded). `signer` is the principal under which the
    public key is listed in the study's `allowed_signers` file.

    Returns the signature; store it with `catalog.add_release_signature`."""
    if release.id not in catalog.releases:
        raise KeyError(f"release {release.id} is not in the catalog; add it first (draft check, ADR-0015)")
    data = manifest_bytes(catalog, release)
    with tempfile.TemporaryDirectory() as tmp:
        msg = Path(tmp) / "manifest.json"
        msg.write_bytes(data)
        proc = _run(["-Y", "sign", "-f", str(key_path), "-n", NAMESPACE, str(msg)])
        if proc.returncode != 0:
            raise SignatureError(f"ssh-keygen -Y sign failed: {proc.stderr.decode().strip()}")
        armored = (Path(tmp) / "manifest.json.sig").read_text()
    return ReleaseSignature(
        release_id=release.id,
        manifest_digest=digest_bytes(data),
        signer=signer,
        key_fingerprint=key_fingerprint(key_path),
        signature=armored,
    )


def verify_manifest(data: bytes, signature: ReleaseSignature, allowed_signers: Path | str) -> None:
    """Check a signature against manifest bytes. Raises SignatureError."""
    if digest_bytes(data) != signature.manifest_digest:
        raise SignatureError(
            f"release {signature.release_id}: the manifest no longer matches what {signature.signer} signed "
            f"({digest_bytes(data)} != {signature.manifest_digest}); a cited record changed"
        )
    with tempfile.TemporaryDirectory() as tmp:
        sig = Path(tmp) / "manifest.sig"
        sig.write_text(signature.signature)
        proc = _run(
            ["-Y", "verify", "-f", str(allowed_signers), "-I", signature.signer, "-n", NAMESPACE, "-s", str(sig)],
            stdin=data,
        )
    if proc.returncode != 0:
        raise SignatureError(f"signature by {signature.signer} does not verify: {(proc.stderr or proc.stdout).decode().strip()}")


def verify_release(catalog: InMemoryCatalog, release: Release, allowed_signers: Path | str) -> list[ReleaseSignature]:
    """Rebuild the manifest from the catalog and verify every signature on the release.
    Returns the signatures (all valid). Raises SignatureError if the release is
    unsigned or any signature fails."""
    sigs = catalog.release_signatures.get(release.id, [])
    if not sigs:
        raise SignatureError(f"release '{release.name}' has no signatures")
    data = manifest_bytes(catalog, release)
    for s in sigs:
        verify_manifest(data, s, allowed_signers)
    return list(sigs)


def export_signed_release(catalog: InMemoryCatalog, release: Release, out_dir: Path | str) -> list[Path]:
    """Write `<name>.manifest.json` and one `.sig` per signature, for a publication
    bundle or reviewer who verifies with plain ssh-keygen (see module docstring)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest = out / f"{release.name}.manifest.json"
    manifest.write_bytes(manifest_bytes(catalog, release))
    paths = [manifest]
    for s in catalog.release_signatures.get(release.id, []):
        stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in s.signer)
        p = out / f"{release.name}.manifest.json.{stem}.sig"
        p.write_text(s.signature)
        paths.append(p)
    return paths


__all__ = [
    "MANIFEST_FORMAT",
    "NAMESPACE",
    "SignatureError",
    "export_signed_release",
    "key_fingerprint",
    "manifest_bytes",
    "release_manifest",
    "sign_release",
    "verify_manifest",
    "verify_release",
]
