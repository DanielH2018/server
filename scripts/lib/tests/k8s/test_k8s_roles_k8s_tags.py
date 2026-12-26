"""`k8s_tags` names every tag of every k8s entry in the service list, each one Flux applies.

Every k8s entry is Flux's, so no key on the entry marks it (ADR-0020).
"""

from lib.k8s_roles import k8s_tags

SERVICES = """\
containers_list:
  - name: bento-pdf
  - name: n8n
    tags: [n8n, n8n-images]
  - name: sonarr
"""


def test_k8s_tags_names_every_tag_of_every_k8s_entry(tmp_path):
    services = tmp_path / "services.yml"
    services.write_text(SERVICES)
    assert k8s_tags(services) == {"bento-pdf", "n8n", "n8n-images", "sonarr"}
