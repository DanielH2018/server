"""The role builder that matrices c, e2e, q, wr and z wrap each case's body in."""

HEAD = """from renderer.builders.shapes import plain, unwrap
from renderer.builders import shapes
def manifests(ctx):
    password = ctx["redis_password"]
    text = f"<{password}>"
    pair = [password, 1]
    d = {}
"""


def builder(body: str, ship: str = "d") -> str:
    """A role builder whose `manifests` runs `body` after `HEAD`, then ships `ship`."""
    lines = "".join("    " + line + "\n" for line in body.splitlines())
    return HEAD + lines + f'    return {{"secret.yaml": [{ship}]}}\n'
