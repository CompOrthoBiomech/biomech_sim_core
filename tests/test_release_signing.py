"""Signed releases (ADR-0016)."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from biomech_sim_core.catalog.signing import (
    NAMESPACE,
    SignatureError,
    export_signed_release,
    release_manifest,
    sign_release,
    verify_release,
)
from biomech_sim_core.models import FileFormat, GenericMeta, Release

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH ssh-keygen")


def _key(tmp_path, name):
    key = tmp_path / name
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)], check=True)
    return key


@pytest.fixture
def released(world, tmp_path):
    tracker = world["tracker"]
    with tracker.activity("analyse", "analysis") as act:
        act.use(world["ct"], "image", materialize=False)
        out = tmp_path / "qoi.txt"
        out.write_text("peak contact pressure 4.2 MPa")
        qoi = act.produce(out, name="qoi", format=FileFormat.OTHER, metadata=GenericMeta(description="QoI"))
    release = Release(study_id=world["study"].id, name="paper-2027", artifact_ids=frozenset({qoi.id}))
    world["catalog"].add_release(release)

    pi, student = _key(tmp_path, "pi"), _key(tmp_path, "student")
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(
        "".join(f'{who}@lab.example namespaces="{NAMESPACE}" {k.with_suffix(".pub").read_text()}' for who, k in [("pi", pi), ("student", student)])
    )
    return world["catalog"], release, qoi, pi, student, allowed


def test_manifest_covers_upstream_lineage_and_excludes_labels(released):
    cat, release, *_ = released
    m = release_manifest(cat, release)
    names = [a["name"] for a in m["artifacts"]]
    assert sorted(names) == ["knee_ct", "qoi"]  # upstream pinned
    assert all("labels" not in a for a in m["artifacts"])
    assert len(m["activities"]) == 1 and len(m["workflow_runs"]) == 1 and len(m["environments"]) == 1
    assert release_manifest(cat, release) == m  # deterministic


def test_sign_and_verify_with_two_signers(released):
    cat, release, _, pi, student, allowed = released
    for key, who in [(student, "student@lab.example"), (pi, "pi@lab.example")]:
        cat.add_release_signature(sign_release(cat, release, key, who))
    assert [s.signer for s in verify_release(cat, release, allowed)] == ["student@lab.example", "pi@lab.example"]
    with pytest.raises(ValueError, match="already signed"):
        cat.add_release_signature(sign_release(cat, release, pi, "pi@lab.example"))


def test_relabelling_keeps_signature_valid_but_changed_records_break_it(released):
    cat, release, qoi, pi, _, allowed = released
    cat.add_release_signature(sign_release(cat, release, pi, "pi@lab.example"))

    cat.artifacts[qoi.id] = qoi.model_copy(update={"labels": {"status": "accepted"}})
    verify_release(cat, release, allowed)

    tampered = "sha256:" + "0" * 64
    cat.artifacts[qoi.id] = qoi.model_copy(update={"digest": tampered})
    with pytest.raises(SignatureError, match="no longer matches"):
        verify_release(cat, release, allowed)


def test_unknown_signer_and_wrong_principal_fail(released, tmp_path):
    cat, release, _, _, _, allowed = released
    stranger = _key(tmp_path, "stranger")
    cat.add_release_signature(sign_release(cat, release, stranger, "pi@lab.example"))  # claims to be the PI
    with pytest.raises(SignatureError, match="does not verify"):
        verify_release(cat, release, allowed)


def test_unsigned_release_does_not_verify(released):
    cat, release, *_, allowed = released
    with pytest.raises(SignatureError, match="no signatures"):
        verify_release(cat, release, allowed)


def test_exported_manifest_verifies_with_plain_ssh_keygen(released, tmp_path):
    cat, release, _, pi, _, allowed = released
    cat.add_release_signature(sign_release(cat, release, pi, "pi@lab.example"))
    manifest, sig = export_signed_release(cat, release, tmp_path / "bundle")
    proc = subprocess.run(
        ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", "pi@lab.example", "-n", NAMESPACE, "-s", str(sig)],
        input=manifest.read_bytes(),
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
