"""The context of one image build: the files buildctl reads, each name mapped to its text.

`task_inputs.image_contexts` calls `context_data` for each `image_builder_builds` entry of a
role. The renderer writes the files under `DIR/images/<name>/`, and `derived.content_tag`
hashes them into the tag the image is pushed under.
"""

from pathlib import Path

from renderer.renderer_lib.environment import lookup_render, renderer_env


def context_data(variables: dict) -> dict[str, str]:
    """The files of a build's context, each file name mapped to its text.

    `image_builder_dockerfile` renders as a template to the file `Dockerfile`, the name
    buildctl looks for. Each `image_builder_context` source renders as a template too, and
    each `image_builder_context_files` source is read as it is, for a file whose braces
    Jinja must not touch. Both map a source path to the file's name in the context, which
    is the path a `COPY` finds it under. Every text ends in one newline, after its trailing
    whitespace is cut.

    Args:
        variables: The build's variables, as `task_inputs.site_variables` returns them.

    Raises:
        ValueError: Two sources write the same file.
        jinja2.TemplateError: A template will not render.
    """
    env = renderer_env(Path(variables["role_path"]) / "templates", variables)
    sources = [
        (variables["image_builder_dockerfile"], "Dockerfile", True),
        *((s, d, True) for s, d in sorted(variables["image_builder_context"].items())),
        *(
            (s, d, False)
            for s, d in sorted(variables["image_builder_context_files"].items())
        ),
    ]
    data: dict[str, str] = {}
    for src, dest, templated in sources:
        if dest in data:
            raise ValueError(f"two sources write {dest}, {src} among them")
        path = Path(src)
        text = lookup_render(env, path, variables) if templated else path.read_text()
        data[dest] = f"{text.rstrip()}\n"
    return data
