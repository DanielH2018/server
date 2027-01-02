from lib.facts.pins import image_pins
from lib.repo_paths import REPO


def test_the_real_tree_names_the_image_pins_it_must_find():
    """A role default and an inventory var; a built image pins nothing."""
    pins = image_pins(REPO)
    assert ("zot_k8s_image", "k8s/roles/zot/defaults/main.yml") in {
        p[1:] for p in pins["ghcr.io/project-zot/zot"]
    }
    assert pins["grafana/loki"][0][1:] == ("k8s_loki_image", "k8s/vars.yml")
    assert not [name for name in pins if "{{" in name or "code-server" in name]
