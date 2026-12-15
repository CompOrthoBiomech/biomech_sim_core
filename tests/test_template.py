"""The study template (copier) and the reference workflows must not drift apart."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: Files the template owns verbatim: a study gets them, and `copier update` changes them.
SHARED = [
    "Snakefile",
    "profiles/slurm/config.yaml",
    "config/cluster.yaml",
    "profiles/remote/config.yaml",
    "config/remote.yaml",
    ".gitignore",
    "steps/__init__.py",
]


@pytest.mark.parametrize("workflow", ["knee_fe", "knee_contact"])
@pytest.mark.parametrize("name", SHARED)
def test_reference_workflows_match_template(workflow, name):
    assert (ROOT / "workflows" / workflow / name).read_text() == (ROOT / "template" / name).read_text(), (
        f"workflows/{workflow}/{name} differs from template/{name}: change both (studies get the template's copy)"
    )


def test_knee_contact_model_is_the_template_example():
    assert (ROOT / "workflows/knee_contact/steps/model_definition.py").read_text() == (ROOT / "template/steps/model_definition.py").read_text()


def test_mesh_convergence_workflow_is_shared_with_knee_contact():
    """Template-owned (ADR-0012 decision 5): `copier update` delivers its fixes."""
    template = ROOT / "template" / "{% if mesh_convergence %}workflows{% endif %}" / "mesh_convergence.smk"
    assert (ROOT / "workflows/knee_contact/workflows/mesh_convergence.smk").read_text() == template.read_text(), (
        "workflows/knee_contact/workflows/mesh_convergence.smk differs from the template's: change both"
    )


def render(tmp_path: Path, **answers) -> Path:
    copier = pytest.importorskip("copier")
    out = tmp_path / "study"
    data = {"project_name": "s1", "study_title": "t", **answers}
    copier.run_copy(str(ROOT), out, data=data, defaults=True, unsafe=True, vcs_ref="HEAD", quiet=True)
    return out


@pytest.mark.filterwarnings("ignore::Warning")  # copier: dirty template, local checkout
@pytest.mark.parametrize(("soft", "bone"), [("hex8", "tri3"), ("tet10", "tet4"), ("tet4", "tri3")])
def test_generated_mesh_convergence_config_is_valid(tmp_path, soft, bone):
    import yaml

    from biomech_sim_core.steps.verification import MeshConvergenceParams
    from biomech_sim_core.workflow import deep_merge

    study = render(tmp_path, soft_tissue_element_type=soft, bone_element_type=bone)
    p = MeshConvergenceParams.model_validate(yaml.safe_load((study / "config/mesh_convergence.yaml").read_text())["mesh_convergence"])
    assert list(p.levels) == ["h1_4", "h1_0", "h0_7"] and p.production_level == "h1_0" and p.levels["h1_0"] == {}
    assert any(m.statistic == "rms" and m.assess for m in p.metrics) and not any(m.statistic != "rms" and m.assess for m in p.metrics)
    assert (p.horn_exclusion is not None) == (soft == "hex8")  # horn arc length needs hex menisci
    mesh = yaml.safe_load((study / "config/config.yaml").read_text())["kneemesh"]["mesh"]
    tensors = {m.variable for m in p.metrics if m.assess and m.location == "element"}
    assert tensors == {"nodal stress", "nodal strain"}
    assert tensors <= set(yaml.safe_load((study / "config/config.yaml").read_text())["febio"]["model"]["plot_variables"]) & set(p.thresholds)
    phases = yaml.safe_load((study / "config/config.yaml").read_text())["febio"]["model"]["joint"]["phases"]
    free = {"e1", "e2", "e3"} - {a for ph in phases for a in ph.get("translation", {})}
    assert p.replay == {} and p.free_bodies == {"femur": ["x", "y"]} and free >= {"e1", "e2"}
    assert p.criterion == "gamma" and p.gamma is not None and p.gamma.pass_rate == 0.95
    size = "max_size" if soft.startswith("tet") else "element_size"
    sizes = [deep_merge(mesh, lv)["femoral_cartilage"].get(size) for lv in p.levels.values()]
    assert sizes == [1.4, 1.0, 0.7]  # the production level is the production mesh
    assert (study / "workflows/mesh_convergence.smk").read_text() == (ROOT / "workflows/knee_contact/workflows/mesh_convergence.smk").read_text()


@pytest.mark.filterwarnings("ignore::Warning")
def test_mesh_convergence_is_optional(tmp_path):
    study = render(tmp_path, mesh_convergence=False)
    assert not (study / "workflows").exists() and not (study / "config/mesh_convergence.yaml").exists()
    assert (study / "Snakefile").exists() and "Mesh convergence" not in (study / "README.md").read_text()
