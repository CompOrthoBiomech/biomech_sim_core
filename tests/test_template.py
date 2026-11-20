"""The study template (copier) and the reference workflows must not drift apart."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: Files the template owns verbatim: a study gets them, and `copier update` changes them.
SHARED = ["Snakefile", "profiles/kamiak/config.yaml", "config/kamiak.yaml", ".gitignore", "steps/__init__.py"]


@pytest.mark.parametrize("workflow", ["knee_fe", "knee_contact"])
@pytest.mark.parametrize("name", SHARED)
def test_reference_workflows_match_template(workflow, name):
    assert (ROOT / "workflows" / workflow / name).read_text() == (ROOT / "template" / name).read_text(), (
        f"workflows/{workflow}/{name} differs from template/{name}: change both (studies get the template's copy)"
    )


def test_knee_contact_model_is_the_template_example():
    assert (ROOT / "workflows/knee_contact/steps/model_definition.py").read_text() == (ROOT / "template/steps/model_definition.py").read_text()
